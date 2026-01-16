"""
Token usage tracking for Claude Memory.

Reads token usage from Claude's JSONL transcript files and aggregates
per-session statistics. Stores session usage in ~/.claude-memory/usage.jsonl.

Token types tracked:
- input_tokens: Regular input tokens
- output_tokens: Output tokens generated
- cache_creation_input_tokens: Tokens cached for future use
- cache_read_input_tokens: Tokens read from cache (cheaper)
"""

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Optional


def get_claude_project_dir(cwd: str) -> Optional[Path]:
    """
    Find the Claude project directory for a given working directory.

    Claude stores transcripts in ~/.claude/projects/-path-to-project/
    where dashes replace slashes in the path.
    """
    claude_projects = Path.home() / ".claude" / "projects"
    if not claude_projects.exists():
        return None

    # Convert cwd to Claude's naming convention
    # /var/tmp/foo/bar -> -var-tmp-foo-bar
    project_name = cwd.replace("/", "-")
    if project_name.startswith("-"):
        pass  # Already has leading dash
    else:
        project_name = "-" + project_name

    project_dir = claude_projects / project_name
    if project_dir.exists():
        return project_dir

    # Try partial matches (cwd might be subdirectory of project)
    for p in claude_projects.iterdir():
        if p.is_dir() and project_name.startswith(p.name):
            return p

    return None


def get_session_transcript_path(cwd: str, session_id: str) -> Optional[Path]:
    """Get path to Claude's JSONL transcript for a session."""
    project_dir = get_claude_project_dir(cwd)
    if not project_dir:
        return None

    transcript = project_dir / f"{session_id}.jsonl"
    if transcript.exists():
        return transcript

    return None


def extract_usage_from_transcript(transcript_path: Path) -> dict:
    """
    Extract token usage from a Claude JSONL transcript.

    Returns aggregated totals:
    {
        "input_tokens": int,
        "output_tokens": int,
        "cache_creation_input_tokens": int,
        "cache_read_input_tokens": int,
        "message_count": int,
        "last_model": str
    }
    """
    totals = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "message_count": 0,
        "last_model": None
    }

    try:
        with open(transcript_path, "r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)

                    # Only assistant messages have usage data
                    if entry.get("type") != "assistant":
                        continue

                    message = entry.get("message", {})
                    usage = message.get("usage", {})

                    if not usage:
                        continue

                    totals["input_tokens"] += usage.get("input_tokens", 0)
                    totals["output_tokens"] += usage.get("output_tokens", 0)
                    totals["cache_creation_input_tokens"] += usage.get("cache_creation_input_tokens", 0)
                    totals["cache_read_input_tokens"] += usage.get("cache_read_input_tokens", 0)
                    totals["message_count"] += 1

                    model = message.get("model")
                    if model:
                        totals["last_model"] = model

                except json.JSONDecodeError:
                    continue

    except Exception:
        pass

    return totals


def save_session_usage(
    memory_root: Path,
    session_id: str,
    cwd: str,
    project_id: int,
    usage: dict,
    ended_at: Optional[str] = None
):
    """
    Save session usage to the usage log.

    Appends to ~/.claude-memory/usage.jsonl with format:
    {
        "session_id": str,
        "project_id": int,
        "cwd": str,
        "timestamp": str,
        "input_tokens": int,
        "output_tokens": int,
        "cache_creation_input_tokens": int,
        "cache_read_input_tokens": int,
        "total_input": int,  # input + cache_read
        "total_output": int,
        "message_count": int,
        "model": str
    }
    """
    usage_log = memory_root / "usage.jsonl"

    # Calculate totals
    total_input = usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0)
    total_output = usage.get("output_tokens", 0)

    entry = {
        "session_id": session_id,
        "project_id": project_id,
        "cwd": cwd,
        "timestamp": ended_at or datetime.now().isoformat(),
        "input_tokens": usage.get("input_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        "cache_creation_input_tokens": usage.get("cache_creation_input_tokens", 0),
        "cache_read_input_tokens": usage.get("cache_read_input_tokens", 0),
        "total_input": total_input,
        "total_output": total_output,
        "message_count": usage.get("message_count", 0),
        "model": usage.get("last_model")
    }

    try:
        with open(usage_log, "a") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception:
        pass


def collect_session_usage(memory_root: Path, cwd: str, session_id: str, project_id: int):
    """
    Collect and save token usage for a session.

    Call this on session end/stop to capture usage.
    """
    transcript_path = get_session_transcript_path(cwd, session_id)
    if not transcript_path:
        return None

    usage = extract_usage_from_transcript(transcript_path)

    if usage["message_count"] > 0:
        save_session_usage(memory_root, session_id, cwd, project_id, usage)

    return usage


def get_usage_summary(memory_root: Path, days: int = 7) -> dict:
    """
    Get usage summary for the last N days.

    Returns:
    {
        "total_input_tokens": int,
        "total_output_tokens": int,
        "total_cache_read": int,
        "total_cache_creation": int,
        "session_count": int,
        "by_project": {project_id: {...}}
    }
    """
    usage_log = memory_root / "usage.jsonl"
    if not usage_log.exists():
        return {"total_input_tokens": 0, "total_output_tokens": 0, "session_count": 0}

    from datetime import timedelta
    cutoff = datetime.now() - timedelta(days=days)

    summary = {
        "total_input_tokens": 0,
        "total_output_tokens": 0,
        "total_cache_read": 0,
        "total_cache_creation": 0,
        "session_count": 0,
        "by_project": {}
    }

    try:
        with open(usage_log, "r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                    ts = datetime.fromisoformat(entry.get("timestamp", ""))
                    if ts < cutoff:
                        continue

                    summary["total_input_tokens"] += entry.get("input_tokens", 0) + entry.get("cache_read_input_tokens", 0)
                    summary["total_output_tokens"] += entry.get("output_tokens", 0)
                    summary["total_cache_read"] += entry.get("cache_read_input_tokens", 0)
                    summary["total_cache_creation"] += entry.get("cache_creation_input_tokens", 0)
                    summary["session_count"] += 1

                    # Aggregate by project
                    pid = str(entry.get("project_id", "unknown"))
                    if pid not in summary["by_project"]:
                        summary["by_project"][pid] = {
                            "cwd": entry.get("cwd"),
                            "input_tokens": 0,
                            "output_tokens": 0,
                            "session_count": 0
                        }
                    proj = summary["by_project"][pid]
                    proj["input_tokens"] += entry.get("input_tokens", 0) + entry.get("cache_read_input_tokens", 0)
                    proj["output_tokens"] += entry.get("output_tokens", 0)
                    proj["session_count"] += 1

                except (json.JSONDecodeError, ValueError):
                    continue

    except Exception:
        pass

    return summary
