#!/bin/bash
#
# PreToolUse Hook - Detect churn and inject relevant context
#
# This hook:
# 1. Tracks tool calls within the session
# 2. Detects repetitive patterns (churn)
# 3. Injects warnings when churn is detected
# 4. Optionally searches memory for relevant prior knowledge
#

set -e

CLAUDE_MEMORY_ROOT="${CLAUDE_MEMORY_ROOT:-$HOME/.claude-memory}"

# Read tool info from stdin
INPUT=$(cat)
TOOL_NAME=$(echo "$INPUT" | jq -r '.tool_name // empty')
TOOL_INPUT=$(echo "$INPUT" | jq -r '.tool_input // {}')
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')

# Only track certain tools for churn detection
case "$TOOL_NAME" in
    Grep|Read|WebSearch|WebFetch|Glob)
        ;;
    *)
        echo "{}"
        exit 0
        ;;
esac

# Session-specific tracking file
SESSION_TRACK_DIR="$CLAUDE_MEMORY_ROOT/sessions/tracking"
mkdir -p "$SESSION_TRACK_DIR"

if [ -z "$SESSION_ID" ]; then
    SESSION_ID="unknown_$$"
fi

TRACK_FILE="$SESSION_TRACK_DIR/${SESSION_ID}.jsonl"

# Extract key identifier for this tool call
case "$TOOL_NAME" in
    Grep)
        TOOL_KEY=$(echo "$TOOL_INPUT" | jq -r '.pattern // empty')
        ;;
    Read)
        TOOL_KEY=$(echo "$TOOL_INPUT" | jq -r '.file_path // empty')
        ;;
    WebSearch)
        TOOL_KEY=$(echo "$TOOL_INPUT" | jq -r '.query // empty')
        ;;
    Glob)
        TOOL_KEY=$(echo "$TOOL_INPUT" | jq -r '.pattern // empty')
        ;;
    *)
        TOOL_KEY=""
        ;;
esac

if [ -z "$TOOL_KEY" ]; then
    echo "{}"
    exit 0
fi

# Count previous occurrences of this tool+key
PREV_COUNT=0
PREV_RESULTS=""

if [ -f "$TRACK_FILE" ]; then
    # Count matching entries
    PREV_COUNT=$(grep -c "\"tool\":\"$TOOL_NAME\",\"key\":\"$TOOL_KEY\"" "$TRACK_FILE" 2>/dev/null || echo "0")

    # Get previous results if this is a repeat
    if [ "$PREV_COUNT" -gt 0 ]; then
        PREV_RESULTS=$(grep "\"tool\":\"$TOOL_NAME\",\"key\":\"$TOOL_KEY\"" "$TRACK_FILE" | tail -1 | jq -r '.result_summary // empty' 2>/dev/null || echo "")
    fi
fi

# Log this tool call
TIMESTAMP=$(date -Iseconds)
echo "{\"ts\":\"$TIMESTAMP\",\"tool\":\"$TOOL_NAME\",\"key\":\"$TOOL_KEY\"}" >> "$TRACK_FILE"

# Check for churn (2+ repeats)
if [ "$PREV_COUNT" -ge 2 ]; then
    # Churn detected! Inject warning
    WARNING="[CHURN DETECTED] You have searched for '$TOOL_KEY' $PREV_COUNT times already in this session."

    if [ -n "$PREV_RESULTS" ]; then
        WARNING="$WARNING Previous finding: $PREV_RESULTS"
    fi

    WARNING="$WARNING Consider using memory_remember to store this finding so you don't repeat this search."

    # Escape for JSON
    WARNING_ESCAPED=$(echo "$WARNING" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.read().strip()))')

    cat << EOF
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "additionalContext": $WARNING_ESCAPED
  }
}
EOF
    exit 0
fi

# For first/second use of research tools, check if we have relevant memories
if [ "$PREV_COUNT" -lt 2 ]; then
    case "$TOOL_NAME" in
        Grep|WebSearch)
            # Search memory for relevant prior knowledge
            MEMORY_RESULTS=$("$CLAUDE_MEMORY_ROOT/venv/bin/python3" << EOF 2>/dev/null || echo ""
import sys
sys.path.insert(0, "$CLAUDE_MEMORY_ROOT/lib")
from db import MemoryDB
from search import MemorySearch
from pathlib import Path
import json

db = MemoryDB(Path("$CLAUDE_MEMORY_ROOT/memory.db"))
search = MemorySearch(db)

# Get most recent project
import sqlite3
conn = sqlite3.connect("$CLAUDE_MEMORY_ROOT/memory.db")
cursor = conn.cursor()
cursor.execute("SELECT id FROM projects ORDER BY updated_at DESC LIMIT 1")
row = cursor.fetchone()
project_id = row[0] if row else 1
conn.close()

results = search.search("$TOOL_KEY", project_id, limit=2)

if results and results[0].get("score", 0) > 0.5:
    # High-confidence match found
    r = results[0]
    print(f"[MEMORY] Prior knowledge found: {r['question']} -> {r['answer'][:150]}")
else:
    print("")
EOF
)
            if [ -n "$MEMORY_RESULTS" ]; then
                MEMORY_ESCAPED=$(echo "$MEMORY_RESULTS" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.read().strip()))')

                cat << EOF
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "additionalContext": $MEMORY_ESCAPED
  }
}
EOF
                exit 0
            fi
            ;;
    esac
fi

echo "{}"
