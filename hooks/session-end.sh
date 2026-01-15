#!/bin/bash
#
# SessionEnd Hook - Save session transcript and optionally analyze for missed knowledge
#
# This hook:
# 1. Saves the session transcript for future analysis
# 2. Optionally uses claude -p to extract unrecorded valuable knowledge
#

set -e

CLAUDE_MEMORY_ROOT="${CLAUDE_MEMORY_ROOT:-$HOME/.claude-memory}"

# Read session info from stdin
INPUT=$(cat)
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')
TRANSCRIPT=$(echo "$INPUT" | jq -r '.transcript // empty')

if [ -z "$SESSION_ID" ]; then
    echo "{}"
    exit 0
fi

# Save transcript to sessions directory
SESSIONS_DIR="$CLAUDE_MEMORY_ROOT/sessions"
mkdir -p "$SESSIONS_DIR"

TIMESTAMP=$(date +%Y%m%d_%H%M%S)
TRANSCRIPT_FILE="$SESSIONS_DIR/${SESSION_ID}_${TIMESTAMP}.json"

echo "$INPUT" > "$TRANSCRIPT_FILE"

# Optional: Run async analysis to extract missed knowledge
# This is expensive (uses claude -p) so only run if configured
CONFIG_FILE="$CLAUDE_MEMORY_ROOT/config.json"
RUN_ANALYSIS=false

if [ -f "$CONFIG_FILE" ]; then
    RUN_ANALYSIS=$(jq -r '.analyze_sessions // false' "$CONFIG_FILE")
fi

if [ "$RUN_ANALYSIS" = "true" ] && [ -n "$TRANSCRIPT" ]; then
    # Run analysis in background to not block session end
    (
        # Use claude CLI with haiku for cheap analysis
        ANALYSIS=$(claude -p --model haiku "
Analyze this Claude Code session transcript and extract valuable knowledge that should be remembered for future sessions.

Look for:
1. USER PREFERENCES: Any preferences the user expressed (coding style, tools, patterns)
2. PROJECT DECISIONS: Architectural or implementation decisions made
3. DISCOVERED FACTS: Important facts about the codebase that were discovered

Format as JSON:
{
  \"memories\": [
    {\"question\": \"<what question does this answer>\", \"answer\": \"<concise finding>\", \"type\": \"preference|decision|research\"}
  ]
}

Only include HIGH VALUE items that would save significant time in future sessions.
If nothing valuable was discovered, return {\"memories\": []}.

TRANSCRIPT:
$TRANSCRIPT
" 2>/dev/null || echo '{"memories": []}')

        # Store extracted memories
        echo "$ANALYSIS" | jq -c '.memories[]?' 2>/dev/null | while read -r mem; do
            if [ -n "$mem" ]; then
                QUESTION=$(echo "$mem" | jq -r '.question // empty')
                ANSWER=$(echo "$mem" | jq -r '.answer // empty')
                TYPE=$(echo "$mem" | jq -r '.type // "research"')

                if [ -n "$QUESTION" ] && [ -n "$ANSWER" ]; then
                    "$CLAUDE_MEMORY_ROOT/venv/bin/python3" << EOF
import sys
sys.path.insert(0, "$CLAUDE_MEMORY_ROOT/lib")
from db import MemoryDB
from pathlib import Path

db = MemoryDB(Path("$CLAUDE_MEMORY_ROOT/memory.db"))

# Get project ID from the session (we'd need to track this properly)
# For now, use the most recent project
import sqlite3
conn = sqlite3.connect("$CLAUDE_MEMORY_ROOT/memory.db")
cursor = conn.cursor()
cursor.execute("SELECT id FROM projects ORDER BY updated_at DESC LIMIT 1")
row = cursor.fetchone()
project_id = row[0] if row else 1
conn.close()

db.add_memory(
    project_id=project_id,
    question="$QUESTION",
    answer="$ANSWER",
    memory_type="$TYPE",
    source="analysis"
)
EOF
                fi
            fi
        done
    ) &
fi

echo "{}"
