# Claude Memory System - Implementation Plan

## Goal

Reduce wasted work by making Claude's research pay off across sessions:
1. **Don't repeat research** - Remember what was discovered
2. **Don't repeat user Q&A** - Remember user preferences/decisions
3. **Detect churn** - Notice when Claude is spinning on the same problem
4. **Log everything** - Enable post-session analysis

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────┐
│                    MCP Server (Claude-facing)                │
│  memory.search(query) → Find relevant context               │
│  memory.remember({q: a, ...}) → Store knowledge             │
│                                                             │
│  Tool documentation tells Claude:                           │
│  - It's being watched for churn                             │
│  - It should record preferences and research                │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────┐
│                    SQLite Database                           │
│  - Questions/answers (user preferences)                     │
│  - Research findings                                        │
│  - Session logs                                             │
│  - Churn patterns                                           │
└─────────────────────────────────────────────────────────────┘
                              ▲
                              │
┌─────────────────────────────────────────────────────────────┐
│                    Hooks (Background, invisible)             │
│  SessionStart → Log session, detect project/branch          │
│  PreToolUse → Track tool calls, detect churn                │
│  PostToolUse → Capture research (optional, via Haiku)       │
│  SessionEnd → Analyze session, extract patterns             │
└─────────────────────────────────────────────────────────────┘
```

## MCP Tool Design

### Tool: `memory_search`

```python
@mcp.tool()
def memory_search(query: str) -> dict:
    """Search for relevant context from prior sessions.

    Use this when:
    - Starting work on a topic you may have researched before
    - Unsure about project conventions or user preferences
    - Looking for decisions made in previous sessions

    Returns matching memories with relevance scores.
    Results marked [STALE] may reference changed files.
    """
```

### Tool: `memory_remember`

```python
@mcp.tool()
def memory_remember(memories: dict[str, str]) -> dict:
    """Store knowledge for future sessions.

    Use this to record:
    - User preferences and decisions (e.g., {"preferred testing framework": "Jest"})
    - Hard-won research findings (e.g., {"OAuth implementation": "Uses PKCE flow in src/auth/"})
    - Project conventions (e.g., {"error handling pattern": "Use Result type, not exceptions"})

    NOTE: Your tool usage is monitored for churn detection. If you find yourself
    searching for the same thing repeatedly, use this tool to record the answer.

    Args:
        memories: Dict mapping questions/topics to answers/findings
    """
```

### Tool Documentation (Critical)

The MCP tool descriptions serve as the "prompt engineering" - they tell Claude:
1. **It's being watched** - "Your tool usage is monitored for churn detection"
2. **When to record** - "If you find yourself searching repeatedly, record the answer"
3. **What to record** - User preferences, research findings, conventions

## Database Schema

```sql
-- Core memory storage (question → answer format)
CREATE TABLE memories (
    id INTEGER PRIMARY KEY,
    project_id INTEGER REFERENCES projects(id),
    branch_id INTEGER REFERENCES branches(id),

    question TEXT NOT NULL,        -- The question/topic
    answer TEXT NOT NULL,          -- The answer/finding
    type TEXT DEFAULT 'general',   -- 'preference', 'research', 'convention', 'decision'

    file_refs TEXT,                -- JSON [{path, hash}] for staleness
    source TEXT,                   -- 'user', 'claude', 'analysis'
    times_accessed INTEGER DEFAULT 0,

    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- FTS5 for search
CREATE VIRTUAL TABLE memory_fts USING fts5(question, answer, content='memories');

-- Session logs (full transcript storage)
CREATE TABLE session_logs (
    id INTEGER PRIMARY KEY,
    session_id TEXT UNIQUE,
    project_id INTEGER REFERENCES projects(id),
    branch_id INTEGER REFERENCES branches(id),

    transcript TEXT,               -- Full session transcript
    tool_calls TEXT,               -- JSON array of tool calls
    churn_detected BOOLEAN DEFAULT FALSE,

    started_at TIMESTAMP,
    ended_at TIMESTAMP
);

-- Churn patterns (for detection tuning)
CREATE TABLE churn_patterns (
    id INTEGER PRIMARY KEY,
    session_id TEXT REFERENCES session_logs(session_id),
    pattern_type TEXT,             -- 'repeated_search', 'same_file_read', 'similar_query'
    pattern_data TEXT,             -- JSON details
    detected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Projects and branches (same as before)
CREATE TABLE projects (
    id INTEGER PRIMARY KEY,
    name TEXT,
    git_remote TEXT UNIQUE,
    local_path TEXT
);

CREATE TABLE branches (
    id INTEGER PRIMARY KEY,
    project_id INTEGER REFERENCES projects(id),
    name TEXT,
    parent_branch_id INTEGER REFERENCES branches(id),
    UNIQUE(project_id, name)
);
```

## Hook Responsibilities

### SessionStart Hook
```bash
# 1. Detect project/branch from git
# 2. Start session log entry
# 3. Load high-value memories for context injection
# 4. Check for branch merges since last session
```

### PreToolUse Hook
```bash
# 1. Log tool call to session transcript
# 2. Check for churn patterns:
#    - Same Grep pattern seen before?
#    - Same file read multiple times?
#    - Similar WebSearch query?
# 3. If churn detected, inject warning:
#    "You searched for 'auth flow' 2x already. Prior finding: Uses PKCE..."
```

### PostToolUse Hook (Optional)
```bash
# 1. Log tool result to session transcript
# 2. If research-like tool (WebSearch, WebFetch):
#    - Use Haiku to classify if valuable
#    - If valuable, suggest Claude use memory_remember
```

### SessionEnd Hook
```bash
# 1. Save complete session transcript
# 2. Analyze for:
#    - Unrecorded valuable research
#    - User preferences that weren't saved
#    - Churn patterns
# 3. Update churn_patterns table for tuning
```

### Session Analysis via `claude -p`

```bash
#!/bin/bash
# analyze-session.sh - Extract memories from session transcript

TRANSCRIPT="$1"
PROJECT_ID="$2"

# Use Claude CLI with Haiku for cheap analysis
ANALYSIS=$(claude -p --model haiku "
Analyze this Claude Code session transcript and extract:

1. RESEARCH FINDINGS: Facts discovered about the codebase that would be valuable to remember
2. USER PREFERENCES: Any preferences the user expressed (coding style, tools, patterns)
3. DECISIONS MADE: Architectural or implementation decisions

Format as JSON:
{
  \"memories\": [
    {\"question\": \"...\", \"answer\": \"...\", \"type\": \"research|preference|decision\"}
  ]
}

Only include high-value items that would save time in future sessions.
If nothing valuable, return {\"memories\": []}.

TRANSCRIPT:
$TRANSCRIPT
")

# Store extracted memories
echo "$ANALYSIS" | jq -c '.memories[]' | while read -r mem; do
    python3 "$CLAUDE_MEMORY_ROOT/lib/db.py" add_memory \
        "$PROJECT_ID" \
        "$(echo "$mem" | jq -r '.question')" \
        "$(echo "$mem" | jq -r '.answer')" \
        "$(echo "$mem" | jq -r '.type')" \
        "analysis"
done
```

This runs asynchronously after session ends, so it doesn't slow down the user.

## Churn Detection Algorithm

```python
def detect_churn(session_tool_calls: list) -> list[ChurnPattern]:
    patterns = []

    # Track by tool type
    grep_patterns = defaultdict(int)
    read_files = defaultdict(int)
    search_queries = []

    for call in session_tool_calls:
        if call.tool == 'Grep':
            grep_patterns[call.pattern] += 1
            if grep_patterns[call.pattern] >= 2:
                patterns.append(ChurnPattern('repeated_grep', call.pattern))

        elif call.tool == 'Read':
            read_files[call.file] += 1
            if read_files[call.file] >= 3:
                patterns.append(ChurnPattern('repeated_read', call.file))

        elif call.tool == 'WebSearch':
            # Check semantic similarity to previous searches
            for prev in search_queries:
                if similar(call.query, prev, threshold=0.8):
                    patterns.append(ChurnPattern('similar_search', [prev, call.query]))
            search_queries.append(call.query)

    return patterns
```

## Churn Communication Mechanism

When churn is detected in PreToolUse, we have two options:

### Option A: Modify Tool Input (if hook supports it)
```json
{
  "hookSpecificOutput": {
    "modifiedToolInput": {
      "pattern": "auth flow",
      "_churn_warning": "You have searched for 'auth flow' 2x already. Previous finding: 'Uses PKCE in src/auth/oauth.ts'. Consider using memory_remember to store this."
    }
  }
}
```

### Option B: Inject System Context
```json
{
  "hookSpecificOutput": {
    "additionalContext": "[CHURN DETECTED] You searched for 'auth flow' 2x already.\nPrevious finding: Uses PKCE in src/auth/oauth.ts\n\nIMPORTANT: After this search, use memory_remember to record your findings so you don't repeat this work."
  }
}
```

Option B is more reliable since additionalContext is well-supported.

## Pluggable Search Architecture

```python
class SearchMetric(Protocol):
    """Interface for search ranking metrics."""
    name: str
    weight: float

    def score(self, query: str, memory: Memory) -> float:
        """Return 0.0-1.0 relevance score."""
        ...

class BM25Metric(SearchMetric):
    name = "bm25"
    weight = 1.0

    def score(self, query: str, memory: Memory) -> float:
        # FTS5 BM25 score, normalized
        ...

class VectorMetric(SearchMetric):
    name = "vector"
    weight = 0.8

    def score(self, query: str, memory: Memory) -> float:
        # Cosine similarity from embeddings
        ...

class RecencyMetric(SearchMetric):
    name = "recency"
    weight = 0.3

    def score(self, query: str, memory: Memory) -> float:
        # Decay based on age
        days_old = (now - memory.created_at).days
        return max(0, 1 - (days_old / 365))

class FrequencyMetric(SearchMetric):
    name = "frequency"
    weight = 0.2

    def score(self, query: str, memory: Memory) -> float:
        # Boost frequently accessed memories
        return min(1.0, memory.times_accessed / 10)

def hybrid_search(query: str, metrics: list[SearchMetric]) -> list[Memory]:
    """Combine multiple metrics using weighted sum."""
    memories = get_all_memories_for_project()
    scored = []

    for mem in memories:
        total_score = sum(m.weight * m.score(query, mem) for m in metrics)
        total_weight = sum(m.weight for m in metrics)
        scored.append((mem, total_score / total_weight))

    return sorted(scored, key=lambda x: x[1], reverse=True)
```

Configuration in `config.json`:
```json
{
  "search_metrics": [
    {"name": "bm25", "weight": 1.0, "enabled": true},
    {"name": "vector", "weight": 0.8, "enabled": false},
    {"name": "recency", "weight": 0.3, "enabled": true},
    {"name": "frequency", "weight": 0.2, "enabled": true}
  ]
}
```

## Directory Structure

```
~/.claude-memory/
├── memory.db                 # SQLite database
├── sessions/                 # Raw session transcripts (backup)
│   └── {session_id}.jsonl
├── config.json
├── mcp/
│   └── server.py             # MCP server (FastMCP)
├── hooks/
│   ├── session-start.sh
│   ├── pre-tool.sh
│   ├── post-tool.sh
│   └── session-end.sh
├── lib/
│   ├── db.py
│   ├── search.py
│   ├── churn.py
│   └── analyze.py
└── install.sh
```

## Install Script

```bash
#!/bin/bash
# install.sh

# 1. Create directory structure
# 2. Install Python dependencies (fastmcp, sqlite-vec optional)
# 3. Initialize database
# 4. Register MCP server in ~/.claude.json or .mcp.json
# 5. Register hooks in ~/.claude/settings.json
# 6. Pull Ollama model if available (optional)
```

## Implementation Phases

### Phase 1: Core MCP + Question Bank (MVP)
- [ ] Create directory structure
- [ ] Implement SQLite schema (memories table only)
- [ ] Create MCP server with `memory_search` and `memory_remember`
- [ ] Write `install.sh` to register MCP server
- [ ] Test: Claude can store and retrieve Q&A pairs

### Phase 2: Session Logging
- [ ] Add session_logs table
- [ ] Implement SessionStart hook (log session start)
- [ ] Implement SessionEnd hook (save transcript)
- [ ] Store tool calls in structured format

### Phase 3: Churn Detection
- [ ] Add churn_patterns table
- [ ] Implement PreToolUse hook with churn detection
- [ ] Inject warnings when churn detected
- [ ] Update MCP tool docs to reference churn monitoring

### Phase 4: Branch/Project Isolation
- [ ] Add projects/branches tables
- [ ] Detect git project/branch in SessionStart
- [ ] Scope memory queries to project/branch
- [ ] Implement branch merge detection and memory consolidation

### Phase 5: Staleness Tracking
- [ ] Add file_refs column with hash storage
- [ ] Check hashes on memory retrieval
- [ ] Mark stale memories in search results

### Phase 6: Post-Session Analysis (Optional)
- [ ] Haiku-based session analysis
- [ ] Extract unrecorded research
- [ ] Suggest memories to add

## Critical Files to Create

1. `mcp/server.py` - FastMCP server with memory_search and memory_remember
2. `lib/db.py` - Database initialization and CRUD
3. `hooks/pre-tool.sh` - Churn detection and logging
4. `hooks/session-end.sh` - Transcript saving
5. `install.sh` - Installer

## Verification Plan

1. **MCP registration**: Run `claude mcp list`, verify memory server appears
2. **Store memory**: Ask Claude to remember a preference, verify in DB
3. **Retrieve memory**: New session, ask about preference, verify retrieved
4. **Churn detection**: Repeatedly grep same pattern, verify warning appears
5. **Session logging**: End session, verify transcript saved to DB
6. **Branch isolation**: Switch branches, verify memories scoped correctly

## Design Decisions

1. **Haiku via `claude -p`**: Use Claude CLI for classification/analysis instead of direct API calls. This leverages existing auth and avoids API key management.

2. **Pluggable search metrics**: BM25 is the starting point, but the architecture supports multiple ranking signals:
   - BM25 (keyword matching)
   - Vector similarity (Ollama embeddings, optional)
   - Recency weighting
   - Access frequency
   - Custom metrics (pluggable)

3. **Churn response**: When churn detected, modify the tool input or inject context to communicate "you should record this finding." Don't block, but make it clear.

4. **All memories are project-scoped**: No global memories. Each project maintains its own knowledge base.
