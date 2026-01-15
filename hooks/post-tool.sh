#!/bin/bash
#
# PostToolUse Hook - Capture research from tool results
#
# This hook:
# 1. Logs tool usage for session tracking
# 2. For research-like tools, optionally extracts valuable findings
#

set -e

CLAUDE_MEMORY_ROOT="${CLAUDE_MEMORY_ROOT:-$HOME/.claude-memory}"

# Read tool info from stdin
INPUT=$(cat)
TOOL_NAME=$(echo "$INPUT" | jq -r '.tool_name // empty')
TOOL_INPUT=$(echo "$INPUT" | jq -r '.tool_input // {}' | head -c 2000)
TOOL_OUTPUT=$(echo "$INPUT" | jq -r '.tool_output // empty' | head -c 5000)
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')

# Quick exit if not a research-like tool
case "$TOOL_NAME" in
    WebSearch|WebFetch|Task)
        # Always potentially research
        ;;
    Grep)
        # Research if searching docs or patterns
        if ! echo "$TOOL_INPUT" | grep -qiE '(readme|doc|how|what|why|pattern|config|setup|example)'; then
            echo "{}"
            exit 0
        fi
        ;;
    Read)
        # Research if reading docs or config files
        if ! echo "$TOOL_INPUT" | grep -qiE '\.(md|txt|json|yaml|toml|conf|ini)$'; then
            echo "{}"
            exit 0
        fi
        ;;
    *)
        # Not a research tool
        echo "{}"
        exit 0
        ;;
esac

# Skip if output is too small (probably not valuable)
if [ ${#TOOL_OUTPUT} -lt 100 ]; then
    echo "{}"
    exit 0
fi

# Skip if output looks like an error
if echo "$TOOL_OUTPUT" | head -1 | grep -qiE '^(error|failed|not found|no such)'; then
    echo "{}"
    exit 0
fi

# Check config for auto-capture setting
CONFIG_FILE="$CLAUDE_MEMORY_ROOT/config.json"
AUTO_CAPTURE=false

if [ -f "$CONFIG_FILE" ]; then
    AUTO_CAPTURE=$(jq -r '.auto_capture_research // false' "$CONFIG_FILE")
fi

if [ "$AUTO_CAPTURE" != "true" ]; then
    # Auto-capture disabled, just log and exit
    echo "{}"
    exit 0
fi

# Run extraction in background to not block tool execution
(
    # Use claude CLI with haiku for cheap extraction
    EXTRACTION=$(claude -p --model haiku "
Extract the key finding from this $TOOL_NAME result.

QUERY/INPUT: $TOOL_INPUT
RESULT (truncated): ${TOOL_OUTPUT:0:2000}

If this contains a valuable, reusable fact about the codebase that would save time in future sessions, respond with JSON:
{\"question\": \"<what question does this answer - be specific>\", \"answer\": \"<concise finding with file paths if relevant>\", \"worth_saving\": true}

Examples of worth saving:
- \"How does auth work?\" -> \"Uses PKCE OAuth flow, implemented in src/auth/oauth.ts\"
- \"What testing framework?\" -> \"Jest with React Testing Library, config in jest.config.js\"
- \"Database schema location\" -> \"Prisma schema at prisma/schema.prisma\"

If this is routine, implementation-specific, or not reusable, respond with:
{\"worth_saving\": false}
" 2>/dev/null || echo '{"worth_saving": false}')

    # Check if worth saving
    WORTH_SAVING=$(echo "$EXTRACTION" | jq -r '.worth_saving // false')

    if [ "$WORTH_SAVING" = "true" ]; then
        QUESTION=$(echo "$EXTRACTION" | jq -r '.question // empty')
        ANSWER=$(echo "$EXTRACTION" | jq -r '.answer // empty')

        if [ -n "$QUESTION" ] && [ -n "$ANSWER" ]; then
            "$CLAUDE_MEMORY_ROOT/venv/bin/python3" << EOF
import sys
sys.path.insert(0, "$CLAUDE_MEMORY_ROOT/lib")
from db import MemoryDB
from pathlib import Path

db = MemoryDB(Path("$CLAUDE_MEMORY_ROOT/memory.db"))

# Get most recent project
import sqlite3
conn = sqlite3.connect("$CLAUDE_MEMORY_ROOT/memory.db")
cursor = conn.cursor()
cursor.execute("SELECT id FROM projects ORDER BY updated_at DESC LIMIT 1")
row = cursor.fetchone()
project_id = row[0] if row else 1
conn.close()

# Check for duplicate
existing = db.search_exact(project_id, "$QUESTION")
if not existing:
    db.add_memory(
        project_id=project_id,
        question="$QUESTION",
        answer="$ANSWER",
        memory_type="research",
        source="auto_capture"
    )
EOF
        fi
    fi
) &

echo "{}"
