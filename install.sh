#!/bin/bash
#
# Claude Memory - Installation Script
#
# Installs the Claude Memory system for persistent project memory.
#
# Usage:
#   ./install.sh           # Install to ~/.claude-memory
#   ./install.sh /path     # Install to custom path
#

set -e

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Installation directory
INSTALL_DIR="${1:-$HOME/.claude-memory}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo -e "${BLUE}  Claude Memory - Installation${NC}"
echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo ""
echo -e "Install directory: ${GREEN}$INSTALL_DIR${NC}"
echo ""

# Check Python version
echo -e "${YELLOW}Checking dependencies...${NC}"

if ! command -v python3 &> /dev/null; then
    echo -e "${RED}Error: python3 is required but not installed.${NC}"
    exit 1
fi

PYTHON_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
PYTHON_MAJOR=$(echo "$PYTHON_VERSION" | cut -d. -f1)
PYTHON_MINOR=$(echo "$PYTHON_VERSION" | cut -d. -f2)

if [ "$PYTHON_MAJOR" -lt 3 ] || ([ "$PYTHON_MAJOR" -eq 3 ] && [ "$PYTHON_MINOR" -lt 9 ]); then
    echo -e "${RED}Error: Python 3.9+ required, found $PYTHON_VERSION${NC}"
    exit 1
fi
echo -e "  ${GREEN}✓${NC} Python $PYTHON_VERSION"

# Check for jq (optional but recommended)
if command -v jq &> /dev/null; then
    echo -e "  ${GREEN}✓${NC} jq installed"
    HAS_JQ=true
else
    echo -e "  ${YELLOW}⚠${NC} jq not installed (optional, for config editing)"
    HAS_JQ=false
fi

# Create directory structure
echo ""
echo -e "${YELLOW}Creating directory structure...${NC}"
mkdir -p "$INSTALL_DIR"/{bin,lib,sessions}
echo -e "  ${GREEN}✓${NC} Created $INSTALL_DIR"

# Copy files
echo ""
echo -e "${YELLOW}Installing files...${NC}"

# Copy bin
cp "$SCRIPT_DIR/bin/claude-memory" "$INSTALL_DIR/bin/"
chmod +x "$INSTALL_DIR/bin/claude-memory"
echo -e "  ${GREEN}✓${NC} Installed bin/claude-memory"

# Copy lib
cp "$SCRIPT_DIR/lib/"*.py "$INSTALL_DIR/lib/"
echo -e "  ${GREEN}✓${NC} Installed lib/*.py"

# Hooks are now handled by bin/claude-memory subcommands

# Create default config
if [ ! -f "$INSTALL_DIR/config.json" ]; then
    cat > "$INSTALL_DIR/config.json" << 'EOF'
{
  "search_metrics": [
    {"name": "bm25", "weight": 1.0, "enabled": true},
    {"name": "model2vec", "weight": 0.6, "enabled": true},
    {"name": "recency", "weight": 0.3, "enabled": true},
    {"name": "frequency", "weight": 0.2, "enabled": true},
    {"name": "reliability", "weight": 0.4, "enabled": true}
  ]
}
EOF
    echo -e "  ${GREEN}✓${NC} Created config.json"
fi

# Install Python dependencies
echo ""
echo -e "${YELLOW}Installing Python dependencies...${NC}"

# Create/use virtual environment if possible
if [ -d "$INSTALL_DIR/venv" ]; then
    source "$INSTALL_DIR/venv/bin/activate"
elif python3 -m venv --help &> /dev/null; then
    echo -e "  Creating virtual environment..."
    python3 -m venv "$INSTALL_DIR/venv"
    source "$INSTALL_DIR/venv/bin/activate"
    echo -e "  ${GREEN}✓${NC} Created virtual environment"
fi

# Install model2vec (lightweight, ~10MB)
pip install --quiet --upgrade pip
if pip install --quiet model2vec numpy; then
    echo -e "  ${GREEN}✓${NC} Installed model2vec"
else
    echo -e "  ${YELLOW}⚠${NC} model2vec installation failed (semantic search disabled)"
fi

# Download the model on first install
echo -e "  Downloading Model2Vec model (one-time, ~10MB)..."
python3 -c "
try:
    from model2vec import StaticModel
    model = StaticModel.from_pretrained('minishlab/potion-base-8M')
    print('  Model downloaded successfully')
except Exception as e:
    print(f'  Warning: Model download failed: {e}')
" 2>/dev/null || echo -e "  ${YELLOW}⚠${NC} Model download will happen on first use"

# Initialize database
echo ""
echo -e "${YELLOW}Initializing database...${NC}"
python3 -c "
import sys
sys.path.insert(0, '$INSTALL_DIR/lib')
from db import MemoryDB
from pathlib import Path
db = MemoryDB(Path('$INSTALL_DIR/memory.db'))
db.init_schema()
print('  Database initialized')
"
echo -e "  ${GREEN}✓${NC} Created memory.db"

# Register MCP server with Claude
echo ""
echo -e "${YELLOW}Registering MCP server...${NC}"

CLAUDE_CONFIG="$HOME/.claude.json"

# Determine python path (use venv if available)
if [ -f "$INSTALL_DIR/venv/bin/python3" ]; then
    PYTHON_PATH="$INSTALL_DIR/venv/bin/python3"
else
    PYTHON_PATH="python3"
fi

if [ "$HAS_JQ" = true ] && [ -f "$CLAUDE_CONFIG" ]; then
    # Update existing config
    TEMP_CONFIG=$(mktemp)
    jq --arg cmd "$PYTHON_PATH" --arg script "$INSTALL_DIR/bin/claude-memory" \
       '.mcpServers.memory = {"command": $cmd, "args": [$script], "type": "stdio"}' \
       "$CLAUDE_CONFIG" > "$TEMP_CONFIG"
    mv "$TEMP_CONFIG" "$CLAUDE_CONFIG"
    echo -e "  ${GREEN}✓${NC} Updated $CLAUDE_CONFIG"
elif [ "$HAS_JQ" = true ]; then
    # Create new config
    jq -n --arg cmd "$PYTHON_PATH" --arg script "$INSTALL_DIR/bin/claude-memory" \
       '{"mcpServers": {"memory": {"command": $cmd, "args": [$script], "type": "stdio"}}}' \
       > "$CLAUDE_CONFIG"
    echo -e "  ${GREEN}✓${NC} Created $CLAUDE_CONFIG"
else
    # Manual instructions
    echo -e "  ${YELLOW}⚠${NC} Please add the following to $CLAUDE_CONFIG:"
    echo ""
    echo '  {'
    echo '    "mcpServers": {'
    echo '      "memory": {'
    echo "        \"command\": \"$PYTHON_PATH\","
    echo "        \"args\": [\"$INSTALL_DIR/bin/claude-memory\"],"
    echo '        "type": "stdio"'
    echo '      }'
    echo '    }'
    echo '  }'
    echo ""
fi

# Set environment variable
echo ""
echo -e "${YELLOW}Setting environment...${NC}"

# Add to shell rc files
for RC_FILE in "$HOME/.bashrc" "$HOME/.zshrc"; do
    if [ -f "$RC_FILE" ]; then
        if ! grep -q "CLAUDE_MEMORY_ROOT" "$RC_FILE"; then
            echo "" >> "$RC_FILE"
            echo "# Claude Memory" >> "$RC_FILE"
            echo "export CLAUDE_MEMORY_ROOT=\"$INSTALL_DIR\"" >> "$RC_FILE"
            echo -e "  ${GREEN}✓${NC} Added to $RC_FILE"
        fi
    fi
done

# Register hooks (optional)
echo ""
echo -e "${YELLOW}Registering hooks (optional)...${NC}"

CLAUDE_SETTINGS="$HOME/.claude/settings.json"

if [ "$HAS_JQ" = true ]; then
    # Create hooks configuration using Python subcommands
    HOOKS_CONFIG=$(cat << EOF
{
  "hooks": {
    "SessionStart": [{
      "hooks": [{
        "type": "command",
        "command": "$PYTHON_PATH $INSTALL_DIR/bin/claude-memory hook session-start",
        "timeout": 5000
      }]
    }],
    "PreToolUse": [{
      "matcher": "*",
      "hooks": [{
        "type": "command",
        "command": "$PYTHON_PATH $INSTALL_DIR/bin/claude-memory hook pre-tool",
        "timeout": 2000
      }]
    }],
    "PostToolUse": [{
      "matcher": "*",
      "hooks": [{
        "type": "command",
        "command": "$PYTHON_PATH $INSTALL_DIR/bin/claude-memory hook post-tool",
        "timeout": 5000
      }]
    }],
    "Stop": [{
      "hooks": [{
        "type": "command",
        "command": "$PYTHON_PATH $INSTALL_DIR/bin/claude-memory hook stop",
        "timeout": 5000
      }]
    }],
    "SessionEnd": [{
      "hooks": [{
        "type": "command",
        "command": "$PYTHON_PATH $INSTALL_DIR/bin/claude-memory hook session-end",
        "timeout": 10000
      }]
    }]
  }
}
EOF
)

    if [ -f "$CLAUDE_SETTINGS" ]; then
        # Merge with existing settings
        TEMP_SETTINGS=$(mktemp)
        jq --argjson hooks "$HOOKS_CONFIG" '. * $hooks' "$CLAUDE_SETTINGS" > "$TEMP_SETTINGS"
        mv "$TEMP_SETTINGS" "$CLAUDE_SETTINGS"
        echo -e "  ${GREEN}✓${NC} Updated $CLAUDE_SETTINGS with hooks"
    else
        # Create new settings
        mkdir -p "$(dirname "$CLAUDE_SETTINGS")"
        echo "$HOOKS_CONFIG" > "$CLAUDE_SETTINGS"
        echo -e "  ${GREEN}✓${NC} Created $CLAUDE_SETTINGS with hooks"
    fi
else
    echo -e "  ${YELLOW}⚠${NC} Install jq to auto-configure hooks, or see README for manual setup"
fi

# Summary
echo ""
echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo -e "${GREEN}  Installation complete!${NC}"
echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
echo ""
echo "Next steps:"
echo ""
echo "1. Restart your shell or run:"
echo -e "   ${YELLOW}export CLAUDE_MEMORY_ROOT=\"$INSTALL_DIR\"${NC}"
echo ""
echo "2. Restart Claude Code to load the MCP server"
echo ""
echo "3. Claude now has access to:"
echo "   - memory_search: Find relevant context from prior sessions"
echo "   - memory_remember: Store knowledge for future sessions"
echo ""
echo "Database location: $INSTALL_DIR/memory.db"
echo ""
