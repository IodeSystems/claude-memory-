# Claude Memory System - Implementation Plan

## Goal

Reduce wasted work by making Claude's research pay off across sessions:
1. **Don't repeat research** - Remember what was discovered
2. **Don't repeat user Q&A** - Remember user preferences/decisions
3. **Detect churn** - Notice when Claude is spinning on the same problem
4. **Log everything** - Enable post-session analysis

## Usefulness Assessment

**High confidence value (80%+):**
- User preferences ("I prefer X") - asked every session otherwise
- Project decisions ("We chose X because Y") - context that's hard to rediscover
- Non-obvious locations ("Config is in unusual place") - saves exploration time

**Medium confidence (50-70%):**
- Churn detection - will Claude actually respond to warnings?
- Auto-capture quality - Haiku extraction may be noisy

**Lower confidence (30-50%):**
- Research capture - most research is session-specific, not reusable
- Branch merge consolidation - complex edge cases

**Overall estimate: 60-70% useful.** The Q&A + preferences alone justify the project. Auto-capture and churn detection are experiments.

**Key insight:** File references with reasons make memories verifiable and contextual. Claude can say "based on src/auth/oauth.ts" and user can check if that's still accurate.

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
    Each result includes:
    - question/answer
    - references: files that support this answer (with reasons)
    - staleness: which referenced files have changed since recording

    Example response:
    {
      "results": [
        {
          "question": "How does authentication work?",
          "answer": "Uses PKCE OAuth flow with refresh tokens",
          "references": [
            {"file": "src/auth/oauth.ts", "reason": "Main OAuth implementation", "stale": false},
            {"file": "src/auth/tokens.ts", "reason": "Token refresh logic", "stale": true}
          ],
          "score": 0.85,
          "source": "claude",
          "created": "2025-01-10"
        }
      ]
    }

    Results with stale references should be verified before relying on them.
    """
```

### Tool: `memory_remember`

```python
@mcp.tool()
def memory_remember(memories: list[dict]) -> dict:
    """Store knowledge for future sessions.

    Use this to record:
    - User preferences and decisions
    - Hard-won research findings
    - Project conventions and patterns

    Each memory should include:
    - question: What question does this answer?
    - answer: The concise answer/finding
    - references: List of relevant files with reasons (optional but recommended)

    Example:
    [
      {
        "question": "What testing framework does this project use?",
        "answer": "Jest with React Testing Library",
        "references": [
          {"file": "jest.config.js", "reason": "Jest configuration"},
          {"file": "src/setupTests.ts", "reason": "RTL setup"}
        ]
      },
      {
        "question": "User's preferred code style",
        "answer": "Functional components, no classes, prefer hooks",
        "references": []
      }
    ]

    NOTE: Your tool usage is monitored for churn detection. If you find yourself
    searching for the same thing repeatedly, use this tool to record the answer.

    Args:
        memories: List of memory objects with question, answer, and optional references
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

    -- File references with reasons (for context and staleness)
    -- JSON: [{"file": "path", "reason": "why relevant", "hash": "sha256"}]
    file_refs TEXT,

    source TEXT,                   -- 'user', 'claude', 'analysis', 'auto_capture'
    times_accessed INTEGER DEFAULT 0,

    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Example file_refs:
-- [
--   {"file": "src/auth/oauth.ts", "reason": "Main OAuth implementation", "hash": "a1b2c3"},
--   {"file": "src/auth/tokens.ts", "reason": "Token refresh logic", "hash": "d4e5f6"}
-- ]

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

### PostToolUse Hook (Research Capture)
```bash
# 1. Log tool result to session transcript
# 2. If research-like tool (WebSearch, WebFetch, Grep, Read):
#    - Quick heuristic check: Is this likely valuable research?
#    - If yes, use `claude -p --model haiku` to extract key findings
#    - Auto-store as memories (source='auto_capture')
# 3. Track what was captured to avoid duplicates
```

### Research Capture Logic

Research is captured automatically via PostToolUse, not just when Claude explicitly calls `memory_remember`.

```bash
#!/bin/bash
# capture-research.sh - Auto-capture research from tool results

TOOL_NAME="$1"
TOOL_INPUT="$2"
TOOL_OUTPUT="$3"
PROJECT_ID="$4"

# Quick heuristic: Is this research-worthy?
is_research_tool() {
    case "$TOOL_NAME" in
        WebSearch|WebFetch) return 0 ;;  # Always research
        Grep)
            # Research if searching docs, patterns, or broad queries
            echo "$TOOL_INPUT" | grep -qiE '(readme|doc|how|what|why|pattern|config|setup)' && return 0
            ;;
        Read)
            # Research if reading docs, config, or non-source files
            echo "$TOOL_INPUT" | grep -qiE '\.(md|txt|json|yaml|toml|conf|ini|env\.example)$' && return 0
            ;;
        Task)
            # Agent research tasks
            return 0
            ;;
    esac
    return 1
}

# Skip if not research-like
is_research_tool || exit 0

# Skip if output is too small (probably not valuable)
[ ${#TOOL_OUTPUT} -lt 100 ] && exit 0

# Skip if output is an error
echo "$TOOL_OUTPUT" | grep -qiE '^(error|failed|not found)' && exit 0

# Use Haiku to extract findings (async, don't block)
claude -p --model haiku "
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
" | {
    read EXTRACTION
    if echo "$EXTRACTION" | jq -e '.worth_saving == true' > /dev/null 2>&1; then
        QUESTION=$(echo "$EXTRACTION" | jq -r '.question')
        ANSWER=$(echo "$EXTRACTION" | jq -r '.answer')

        # Check for duplicate before storing
        EXISTING=$(python3 "$CLAUDE_MEMORY_ROOT/lib/db.py" search_exact "$PROJECT_ID" "$QUESTION")
        if [ -z "$EXISTING" ]; then
            python3 "$CLAUDE_MEMORY_ROOT/lib/db.py" add_memory \
                "$PROJECT_ID" \
                "$QUESTION" \
                "$ANSWER" \
                "research" \
                "auto_capture"
        fi
    fi
} &  # Run in background to not block
```

### Research Capture Sources

| Source | When | Reliability |
|--------|------|-------------|
| `auto_capture` | PostToolUse extracts from tool results | Medium - Haiku may miss context |
| `claude` | Claude explicitly calls `memory_remember` | High - Claude chose to save |
| `user` | User manually adds via CLI | Highest - User verified |
| `analysis` | SessionEnd batch analysis | Medium - Post-hoc extraction |

The system stores the source so we can weight memories by reliability in search ranking.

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

class Model2VecMetric(SearchMetric):
    """Lightweight semantic similarity using Model2Vec.

    Model2Vec distills sentence-transformers into tiny static embeddings:
    - ~10MB model size (vs 600MB for sentence-transformers)
    - <5ms inference (vs 50-100ms + 3s cold start)
    - No PyTorch dependency at runtime
    - Handles semantic variations: "login" ↔ "authentication", "DB" ↔ "database"

    Install: pip install model2vec
    Model: potion-base-8M (~8MB, good quality/size tradeoff)
    """
    name = "model2vec"
    weight = 0.6

    def __init__(self):
        from model2vec import StaticModel
        self.model = StaticModel.from_pretrained("minishlab/potion-base-8M")

    def score(self, query: str, memory: Memory) -> float:
        # Compute cosine similarity between query and memory question+answer
        query_emb = self.model.encode(query)
        memory_emb = self.model.encode(f"{memory.question} {memory.answer}")
        return cosine_similarity(query_emb, memory_emb)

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

class SourceReliabilityMetric(SearchMetric):
    name = "reliability"
    weight = 0.4

    # Higher = more reliable
    SOURCE_WEIGHTS = {
        'user': 1.0,         # User explicitly added
        'claude': 0.9,       # Claude called memory_remember
        'analysis': 0.6,     # Post-session extraction
        'auto_capture': 0.5, # Real-time PostToolUse extraction
    }

    def score(self, query: str, memory: Memory) -> float:
        return self.SOURCE_WEIGHTS.get(memory.source, 0.5)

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
    {"name": "model2vec", "weight": 0.6, "enabled": true},
    {"name": "recency", "weight": 0.3, "enabled": true},
    {"name": "frequency", "weight": 0.2, "enabled": true},
    {"name": "reliability", "weight": 0.4, "enabled": true}
  ]
}
```

### Why Model2Vec over Sentence-Transformers

| Aspect | Sentence-Transformers | Model2Vec |
|--------|----------------------|-----------|
| Model size | ~600MB (with PyTorch) | ~10MB |
| Inference | 50-100ms + 3s cold start | <5ms |
| Dependencies | PyTorch, transformers | Lightweight |
| Quality | Excellent | Good (90-95% of full model) |

Model2Vec handles semantic variations that BM25 misses:
- "login" ↔ "authentication"
- "DB schema" ↔ "database models"
- "config" ↔ "settings" ↔ "configuration"
- Typos and word variations

## Directory Structure

```
~/.claude-memory/
├── memory.db                 # SQLite database
├── sessions/                 # Raw session transcripts (backup)
│   └── {session_id}.jsonl
├── config.json
├── bin/
│   └── claude-memory         # Executable MCP server (#!/usr/bin/env python3)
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
# 2. Install Python dependencies:
#    - fastmcp (MCP server framework)
#    - model2vec (lightweight semantic search, ~10MB)
# 3. Initialize database with FTS5
# 4. Download Model2Vec model (potion-base-8M)
# 5. Register MCP server in ~/.claude.json
# 6. Register hooks in ~/.claude/settings.json
```

### Python Dependencies

```
fastmcp>=0.1.0       # MCP server framework
model2vec>=0.1.0     # Lightweight embeddings (~10MB)
```

Total additional disk space: ~15-20MB (vs 600MB+ for sentence-transformers)

## Implementation Phases

### Phase 1: Core MCP + Question Bank (MVP)
- [ ] Create directory structure
- [ ] Implement SQLite schema (memories table only)
- [ ] Create MCP server with `memory_search` and `memory_remember`
- [ ] Write `install.sh` to register MCP server
- [ ] Test: Claude can store and retrieve Q&A pairs

### Phase 2: Session Logging + Project Detection
- [ ] Add session_logs, projects, branches tables
- [ ] Implement SessionStart hook (detect project/branch, log session)
- [ ] Implement SessionEnd hook (save transcript)
- [ ] Store tool calls in structured format
- [ ] Scope memory queries to project

### Phase 3: Research Capture (PostToolUse)
- [ ] Implement PostToolUse hook with research heuristics
- [ ] Integrate `claude -p --model haiku` for extraction
- [ ] Add duplicate detection before storing
- [ ] Run extraction async (background) to not block
- [ ] Test: WebSearch/Grep results auto-captured as memories

### Phase 4: Churn Detection (PreToolUse)
- [ ] Add churn_patterns table
- [ ] Implement PreToolUse hook with churn detection
- [ ] Track tool calls within session for pattern matching
- [ ] Inject `additionalContext` warnings when churn detected
- [ ] Test: Repeated grep patterns trigger warning

### Phase 5: Branch Isolation + Merge Detection
- [ ] Implement branch hierarchy (parent_branch_id)
- [ ] Query memories from current branch + ancestors
- [ ] Detect branch merges on SessionStart
- [ ] Consolidate memories when branches merge

### Phase 6: Staleness Tracking
- [ ] Add file_refs column with hash storage
- [ ] Extract file paths from research answers
- [ ] Check hashes on memory retrieval
- [ ] Mark stale memories in search results with [STALE]

### Phase 7: Post-Session Analysis
- [ ] SessionEnd runs `claude -p` analysis on full transcript
- [ ] Extract missed research, preferences, decisions
- [ ] Dedupe against existing memories
- [ ] Store with source='analysis'

## Critical Files to Create

1. `bin/claude-memory` - Executable MCP server (single file, chmod +x)
2. `lib/db.py` - Database initialization and CRUD
3. `lib/search.py` - Pluggable search with multiple metrics
4. `hooks/session-start.sh` - Project detection, session init
5. `hooks/pre-tool.sh` - Churn detection and logging
6. `hooks/post-tool.sh` - Research capture with Haiku extraction
7. `hooks/session-end.sh` - Transcript saving and analysis
8. `install.sh` - Installer

### MCP Registration

The executable registers in `~/.claude.json`:
```json
{
  "mcpServers": {
    "memory": {
      "command": "~/.claude-memory/bin/claude-memory",
      "args": [],
      "type": "stdio"
    }
  }
}
```

Claude executes the script directly - no daemon, no separate process to manage.

## Verification Plan

1. **MCP registration**: Run `claude mcp list`, verify memory server appears
2. **Store memory**: Ask Claude to remember a preference, verify in DB
3. **Retrieve memory**: New session, ask about preference, verify retrieved
4. **Churn detection**: Repeatedly grep same pattern, verify warning appears
5. **Session logging**: End session, verify transcript saved to DB
6. **Branch isolation**: Switch branches, verify memories scoped correctly

## Design Decisions

1. **Haiku via `claude -p`**: Use Claude CLI for classification/analysis instead of direct API calls. This leverages existing auth and avoids API key management.

2. **Model2Vec for semantic search**: Use Model2Vec (potion-base-8M) instead of sentence-transformers:
   - 10MB vs 600MB dependencies
   - <5ms vs 50-100ms + cold start
   - Handles "login" ↔ "authentication" variations
   - Install: `pip install model2vec`

3. **Pluggable search metrics**: Multiple ranking signals combined:
   - BM25 (keyword matching) - weight 1.0
   - Model2Vec (semantic similarity) - weight 0.6
   - Recency (newer = better) - weight 0.3
   - Frequency (often accessed = important) - weight 0.2
   - Reliability (user > claude > auto) - weight 0.4

4. **Churn response**: When churn detected, inject `additionalContext` to communicate "you should record this finding." Don't block, but make it clear.

5. **All memories are project-scoped**: No global memories. Each project maintains its own knowledge base.

6. **File references with reasons**: Each memory includes referenced files with explanations, enabling staleness detection and verification.

---

## Revision: Reliable Session Management (Jan 2026)

### Problem: SessionEnd is Unreliable

SessionEnd hook is flaky/missing in Claude Code:
- May not fire on crash, kill, timeout, or terminal disconnect
- VSCode extension has reported premature firing issues
- Feature requests still open (GitHub issues #4318, #4366, #5371)

**Solution**: Don't rely on SessionEnd. Use timeout-based orphan detection triggered on SessionStart.

### Revised Architecture

```
┌──────────────────────────────────────────────────────────────┐
│                      SESSION START                            │
├──────────────────────────────────────────────────────────────┤
│ 1. Register this session as status='active' in DB            │
│ 2. Spawn background cleanup process (with PID-based mutex):  │
│    - Find sessions: status='active' AND last_activity < 30m  │
│    - Mark them status='orphaned'                             │
│    - Run Haiku analysis on orphaned sessions (if enabled)    │
│    - Detect git branch merges, consolidate memories          │
│ 3. Inject context from memories                              │
└──────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌──────────────────────────────────────────────────────────────┐
│                    DURING SESSION                             │
├──────────────────────────────────────────────────────────────┤
│ PreToolUse:                                                  │
│   - Append tool call to session log (JSONL, timestamped)     │
│   - UPDATE session_logs SET last_activity = NOW()            │
│   - Churn detection (existing logic)                         │
│                                                              │
│ PostToolUse:                                                 │
│   - Append tool result to session log                        │
│   - UPDATE last_activity                                     │
│                                                              │
│ Stop (new):                                                  │
│   - Mark session status='idle' (NOT 'ended')                 │
│   - Session may resume, so don't finalize                    │
└──────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌──────────────────────────────────────────────────────────────┐
│              CLEANUP (runs on NEXT session start)             │
├──────────────────────────────────────────────────────────────┤
│ Background process with PID-based mutex:                     │
│                                                              │
│ Lock acquisition:                                            │
│   1. Check ~/.claude-memory/.cleanup.lock                    │
│   2. If exists, read PID and check if process alive          │
│   3. If dead (stale lock), steal lock                        │
│   4. If alive, skip cleanup (another process handling it)    │
│                                                              │
│ Cleanup tasks:                                               │
│   1. SELECT sessions WHERE status='active'                   │
│      AND last_activity < NOW() - 30 minutes                  │
│   2. For each orphaned session:                              │
│      - UPDATE status = 'orphaned'                            │
│      - Queue for Haiku analysis (if config enabled)          │
│   3. Check git for merged branches:                          │
│      - git branch --merged <main-branch>                     │
│      - Consolidate memories from merged → target             │
│      - Mark branches.is_merged = TRUE                        │
│   4. Release lock                                            │
└──────────────────────────────────────────────────────────────┘
```

### Database Schema Updates

```sql
-- Add to session_logs table
ALTER TABLE session_logs ADD COLUMN status TEXT DEFAULT 'active';
-- Values: 'active', 'idle', 'orphaned', 'analyzed'

ALTER TABLE session_logs ADD COLUMN last_activity TIMESTAMP;

-- Add to branches table (already exists but document usage)
-- is_merged BOOLEAN DEFAULT FALSE
-- merged_into_branch_id INTEGER REFERENCES branches(id)
-- merged_at TIMESTAMP
```

### Session Status State Machine

```
                    ┌─────────┐
     SessionStart   │         │
    ─────────────►  │ active  │
                    │         │
                    └────┬────┘
                         │
            ┌────────────┼────────────┐
            │            │            │
            ▼            ▼            ▼
       Stop hook    30min timeout   Crash/Kill
            │            │            │
            ▼            │            │
       ┌────────┐        │            │
       │  idle  │────────┴────────────┘
       └────────┘                │
            │                    │
            │     Cleanup detects no activity
            │                    │
            ▼                    ▼
       ┌──────────┐        ┌──────────┐
       │ orphaned │◄───────│ orphaned │
       └────┬─────┘        └──────────┘
            │
            │  Haiku analysis (if enabled)
            ▼
       ┌──────────┐
       │ analyzed │
       └──────────┘
```

### Config Additions

```json
{
  "orphan_timeout_minutes": 30,
  "auto_analyze_orphaned": false,
  "cleanup_on_session_start": true
}
```

### Lock File Format

```
~/.claude-memory/.cleanup.lock
Contents: {"pid": 12345, "started": "2026-01-15T10:30:00Z"}
```

**Deadlock detection**: If lock file exists but PID is not running, the lock is stale and can be stolen.

### Linear Session Logging Format

Session logs stored as JSONL in `sessions/{session_id}.jsonl`:

```jsonl
{"ts": "2026-01-15T10:30:00Z", "type": "session_start", "cwd": "/path/to/project", "branch": "main"}
{"ts": "2026-01-15T10:30:05Z", "type": "tool_call", "tool": "Grep", "input": {"pattern": "auth"}}
{"ts": "2026-01-15T10:30:06Z", "type": "tool_result", "tool": "Grep", "output_size": 1234, "success": true}
{"ts": "2026-01-15T10:30:10Z", "type": "tool_call", "tool": "Read", "input": {"file_path": "/path/to/auth.ts"}}
{"ts": "2026-01-15T10:30:11Z", "type": "tool_result", "tool": "Read", "output_size": 5678, "success": true}
{"ts": "2026-01-15T10:35:00Z", "type": "stop", "reason": "idle"}
```

### Branch Merge Detection

On cleanup, detect merged branches:

```python
def detect_merged_branches(project_path: str, project_id: int):
    # Get main branch name
    main_branch = get_main_branch(project_path)  # 'main' or 'master'

    # Get merged branches
    result = subprocess.run(
        ["git", "branch", "--merged", main_branch],
        capture_output=True, text=True, cwd=project_path
    )

    merged = [b.strip().lstrip('* ') for b in result.stdout.splitlines()]
    merged = [b for b in merged if b and b != main_branch]

    for branch_name in merged:
        branch = db.get_branch(project_id, branch_name)
        if branch and not branch['is_merged']:
            # Consolidate memories
            consolidate_branch_memories(branch['id'], main_branch_id)
            # Mark as merged
            db.mark_branch_merged(branch['id'], main_branch_id)
```

### Memory Consolidation Strategy

When branch A merges into branch B:
1. Copy all memories from A to B (with branch_id = B)
2. Deduplicate by question similarity (>0.9 semantic match)
3. Keep higher-reliability source on conflict
4. Mark A as merged, preserve original memories (for history)

### Files to Modify

| File | Changes |
|------|---------|
| `lib/db.py` | Add status/last_activity columns, session state methods, branch merge methods |
| `bin/claude-memory` | Rewrite hooks for linear logging, add Stop hook, add cleanup spawn |
| `install.sh` | Register Stop hook |
| `README.md` | Document new behavior |

### Files to Create

| File | Purpose |
|------|---------|
| `lib/cleanup.py` | Background cleanup: mutex, orphan detection, branch merge, Haiku analysis |

### Implementation Order

1. **Schema migration** - Add columns to session_logs
2. **Linear logging** - Rewrite PreToolUse/PostToolUse to append JSONL
3. **Session registration** - SessionStart creates DB entry with status='active'
4. **Stop hook** - Mark session as 'idle'
5. **Cleanup module** - PID-based mutex, orphan detection
6. **Branch merge** - Git detection + memory consolidation
7. **Haiku analysis** - Optional analysis of orphaned sessions
8. **Update install.sh** - Register Stop hook
