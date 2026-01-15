#!/bin/bash
#
# SessionStart Hook - Initialize session and inject relevant context
#
# This hook:
# 1. Detects the current project/branch from git
# 2. Logs session start
# 3. Injects high-value memories as context
#

set -e

CLAUDE_MEMORY_ROOT="${CLAUDE_MEMORY_ROOT:-$HOME/.claude-memory}"

# Read session info from stdin
INPUT=$(cat)
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')
CWD=$(echo "$INPUT" | jq -r '.cwd // empty')

# Use current directory if not provided
if [ -z "$CWD" ]; then
    CWD=$(pwd)
fi

# Detect git info
GIT_REMOTE=""
GIT_BRANCH=""
if [ -d "$CWD/.git" ] || git -C "$CWD" rev-parse --git-dir > /dev/null 2>&1; then
    GIT_REMOTE=$(git -C "$CWD" remote get-url origin 2>/dev/null || echo "")
    GIT_BRANCH=$(git -C "$CWD" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "main")
fi

# Get or create project/branch in database
PROJECT_INFO=$("$CLAUDE_MEMORY_ROOT/venv/bin/python3" << EOF
import sys
sys.path.insert(0, "$CLAUDE_MEMORY_ROOT/lib")
from db import MemoryDB
from pathlib import Path
import json

db = MemoryDB(Path("$CLAUDE_MEMORY_ROOT/memory.db"))
db.init_schema()

project_id = db.get_or_create_project(
    git_remote="${GIT_REMOTE}" if "${GIT_REMOTE}" else None,
    local_path="$CWD"
)

branch_id = None
if "${GIT_BRANCH}":
    branch_id = db.get_or_create_branch(project_id, "${GIT_BRANCH}")

print(json.dumps({"project_id": project_id, "branch_id": branch_id}))
EOF
)

PROJECT_ID=$(echo "$PROJECT_INFO" | jq -r '.project_id')
BRANCH_ID=$(echo "$PROJECT_INFO" | jq -r '.branch_id')

# Get recent high-value memories for context injection
CONTEXT=$("$CLAUDE_MEMORY_ROOT/venv/bin/python3" << EOF
import sys
sys.path.insert(0, "$CLAUDE_MEMORY_ROOT/lib")
from db import MemoryDB
from pathlib import Path

db = MemoryDB(Path("$CLAUDE_MEMORY_ROOT/memory.db"))
memories = db.get_all_memories($PROJECT_ID, limit=5)

if not memories:
    print("")
else:
    lines = ["## Project Memory - Prior Knowledge\\n"]
    for m in memories:
        q = m["question"].replace('"', '\\"')
        a = m["answer"].replace('"', '\\"')[:200]
        lines.append(f"- **{q}**: {a}")
    lines.append("\\n*Use memory_search for more context, memory_remember to store findings.*")
    print("\\n".join(lines))
EOF
)

# Output hook response
if [ -n "$CONTEXT" ]; then
    # Escape for JSON
    CONTEXT_ESCAPED=$(echo "$CONTEXT" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.read()))')

    cat << EOF
{
  "hookSpecificOutput": {
    "hookEventName": "SessionStart",
    "additionalContext": $CONTEXT_ESCAPED
  }
}
EOF
else
    echo "{}"
fi
