# Claude Memory

Persistent project memory for Claude Code. Reduces repeated work by remembering research, user preferences, and project decisions across sessions.

## Features

- **MCP Tools**: `memory_search` and `memory_remember` for explicit knowledge management
- **Hybrid Search**: BM25 keyword matching + Model2Vec semantic similarity
- **Churn Detection**: Warns when Claude repeats the same searches
- **File Staleness**: Tracks file hashes to detect outdated knowledge
- **Project Scoped**: Memories are isolated per git repository

## Installation

```bash
git clone <repo>
cd claude-memory
./install.sh
```

The installer will:
1. Create `~/.claude-memory/` directory
2. Install Python dependencies (model2vec, numpy)
3. Initialize the SQLite database
4. Register the MCP server with Claude Code
5. Set up environment variables

## Usage

### MCP Tools (Claude uses these directly)

**memory_search** - Find relevant context from prior sessions:
```
Claude will search memory when:
- Starting work on a familiar topic
- Unsure about project conventions
- Looking for past decisions
```

**memory_remember** - Store knowledge for future sessions:
```
Claude will store:
- User preferences (coding style, tools)
- Research findings (how things work)
- Project decisions (why we chose X)
```

### Search Ranking

Memories are ranked by multiple signals:
- **BM25** (1.0): Keyword matching
- **Model2Vec** (0.6): Semantic similarity ("login" ↔ "authentication")
- **Recency** (0.3): Newer memories ranked higher
- **Frequency** (0.2): Often-accessed memories boosted
- **Reliability** (0.4): User > Claude > Auto-capture

### Configuration

Edit `~/.claude-memory/config.json`:

```json
{
  "search_metrics": [
    {"name": "bm25", "weight": 1.0, "enabled": true},
    {"name": "model2vec", "weight": 0.6, "enabled": true},
    {"name": "recency", "weight": 0.3, "enabled": true},
    {"name": "frequency", "weight": 0.2, "enabled": true},
    {"name": "reliability", "weight": 0.4, "enabled": true}
  ],
  "auto_capture_research": false,
  "analyze_sessions": false
}
```

### Optional Features

**Auto-capture research** (`auto_capture_research: true`):
- Automatically extracts findings from WebSearch, WebFetch, Task, Grep, Read results
- Filters for research-like queries (READMEs, docs, config files)
- Uses `claude -p --model haiku` (~$0.001-0.01 per capture)
- Runs async in background to not slow down Claude
- Stores as `source: auto_capture` for lower reliability ranking

**Session analysis** (`auto_analyze_orphaned: true`):
- Analyzes orphaned session transcripts to extract missed memories
- Runs during cleanup on next session start
- Extracts: user preferences, research findings, decisions made
- Uses `claude -p --model haiku` (~$0.01-0.05 per session)
- Stores as `source: analysis` for lower reliability ranking

**Branch merge detection** (automatic):
- On session start, detects branches merged into main via `git branch --merged`
- Copies memories from merged branches to main branch
- Deduplicates by question similarity
- Marks branches as merged to prevent re-processing

## Hooks

The system includes Claude Code hooks for background functionality:

| Hook | Purpose |
|------|---------|
| `hook session-start` | Register session, spawn cleanup, inject prior knowledge |
| `hook pre-tool` | Linear logging, churn detection, memory hints |
| `hook post-tool` | Linear logging, optional research capture |
| `hook stop` | Mark session as idle (may resume) |
| `hook session-end` | Mark session as ended (unreliable, backup only) |

**Note:** SessionEnd is unreliable in Claude Code. The system uses timeout-based orphan detection
triggered on the next SessionStart to handle crashed/killed sessions.

To enable hooks, add to `~/.claude/settings.json`:

```json
{
  "hooks": {
    "SessionStart": [{
      "hooks": [{
        "type": "command",
        "command": "~/.claude-memory/venv/bin/python3 ~/.claude-memory/bin/claude-memory hook session-start",
        "timeout": 5000
      }]
    }],
    "PreToolUse": [{
      "matcher": "*",
      "hooks": [{
        "type": "command",
        "command": "~/.claude-memory/venv/bin/python3 ~/.claude-memory/bin/claude-memory hook pre-tool",
        "timeout": 2000
      }]
    }],
    "PostToolUse": [{
      "matcher": "*",
      "hooks": [{
        "type": "command",
        "command": "~/.claude-memory/venv/bin/python3 ~/.claude-memory/bin/claude-memory hook post-tool",
        "timeout": 5000
      }]
    }],
    "Stop": [{
      "hooks": [{
        "type": "command",
        "command": "~/.claude-memory/venv/bin/python3 ~/.claude-memory/bin/claude-memory hook stop",
        "timeout": 5000
      }]
    }],
    "SessionEnd": [{
      "hooks": [{
        "type": "command",
        "command": "~/.claude-memory/venv/bin/python3 ~/.claude-memory/bin/claude-memory hook session-end",
        "timeout": 10000
      }]
    }]
  }
}
```

## Configuration

Create `~/.claude-memory/config.json` to customize behavior:

```json
{
  "orphan_timeout_minutes": 30,
  "auto_analyze_orphaned": false,
  "cleanup_on_session_start": true,
  "auto_capture_research": false
}
```

| Option | Default | Description |
|--------|---------|-------------|
| `orphan_timeout_minutes` | 30 | Minutes of inactivity before session is considered orphaned |
| `auto_analyze_orphaned` | false | Run Haiku analysis on orphaned sessions (costs money) |
| `cleanup_on_session_start` | true | Spawn background cleanup on each session start |
| `auto_capture_research` | false | Auto-capture research from tool results (experimental) |

## CLI Commands

```bash
# Search memories
claude-memory search "how does authentication work"

# Add a memory manually
claude-memory add "What testing framework?" "Jest with React Testing Library"

# View token usage (last 7 days)
claude-memory usage

# View token usage for last N days
claude-memory usage 30
```

## Token Tracking

Claude Memory automatically tracks token usage from Claude Code sessions:
- Collected on session stop/end
- Stored in `~/.claude-memory/usage.jsonl`
- Includes input, output, cache read, and cache creation tokens

View with `claude-memory usage`:
```
=== Token Usage (Last 7 Days) ===

Sessions:      15
Input tokens:  1,234
Output tokens: 56,789
Cache reads:   123,456
Cache created: 78,901

Total tokens:  58,023

--- By Project ---
  .../my-project: 45,000 tokens (8 sessions)
  .../other-project: 13,023 tokens (7 sessions)
```

## File Structure

```
~/.claude-memory/
├── memory.db           # SQLite database
├── config.json         # Configuration
├── usage.jsonl         # Token usage per session
├── cleanup_errors.log  # Error log for diagnostics
├── sessions/           # Session transcripts
├── bin/
│   └── claude-memory   # MCP server + hook handler
├── lib/
│   ├── db.py           # Database operations
│   ├── search.py       # Search implementation
│   ├── usage.py        # Token tracking
│   └── cleanup.py      # Background cleanup
└── venv/               # Python virtual environment
```

## Database Schema

```sql
-- Memories (Q&A format)
memories(
  id, project_id, branch_id,
  question, answer, type,
  file_refs,  -- JSON [{file, reason, hash}]
  source,     -- 'user', 'claude', 'analysis', 'auto_capture'
  times_accessed, created_at
)

-- Projects (git repos or directories)
projects(id, name, git_remote, local_path)

-- Branches (for branch-specific knowledge)
branches(id, project_id, name, parent_branch_id)
```

## Troubleshooting

**MCP server not loading:**
```bash
# Check registration
cat ~/.claude.json | jq '.mcpServers.memory'

# Test manually
echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' | ~/.claude-memory/bin/claude-memory
```

**Search not finding results:**
```bash
# Check database
sqlite3 ~/.claude-memory/memory.db "SELECT question, answer FROM memories LIMIT 5"
```

**Model2Vec not working:**
```bash
# Reinstall
~/.claude-memory/venv/bin/pip install --force-reinstall model2vec
```

## License

MIT
