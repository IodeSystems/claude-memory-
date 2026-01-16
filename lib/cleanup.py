"""
Background cleanup operations for Claude Memory.

Handles:
- PID-based mutex for concurrent cleanup prevention
- Orphaned session detection and marking
- Branch merge detection and memory consolidation
- Optional Haiku analysis of orphaned sessions
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from datetime import datetime
from typing import Optional

# Add lib directory to path for imports
SCRIPT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(SCRIPT_DIR / "lib"))

from db import MemoryDB


class CleanupLock:
    """PID-based mutex for cleanup operations with deadlock detection."""

    def __init__(self, lock_path: Path):
        self.lock_path = lock_path
        self.acquired = False
        self._fd = None

    def _is_process_alive(self, pid: int) -> bool:
        """Check if a process with given PID is still running."""
        try:
            os.kill(pid, 0)  # Signal 0 doesn't kill, just checks
            return True
        except OSError:
            return False

    def acquire(self) -> bool:
        """
        Try to acquire the lock atomically.

        Returns True if lock acquired, False if another process holds it.
        Steals lock if holder PID is dead (deadlock detection).
        """
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)

        # Check for existing lock and dead holder
        if self.lock_path.exists():
            try:
                lock_data = json.loads(self.lock_path.read_text())
                holder_pid = lock_data.get("pid")

                if holder_pid and self._is_process_alive(holder_pid):
                    # Lock is held by a live process
                    return False
                else:
                    # Stale lock - holder is dead, remove it
                    try:
                        self.lock_path.unlink()
                    except FileNotFoundError:
                        pass  # Race: another process removed it
            except (json.JSONDecodeError, KeyError, OSError):
                # Corrupted lock file, try to remove
                try:
                    self.lock_path.unlink()
                except FileNotFoundError:
                    pass

        # Attempt atomic lock creation using O_CREAT | O_EXCL
        try:
            self._fd = os.open(
                str(self.lock_path),
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o644
            )
            # Write lock data
            lock_data = {
                "pid": os.getpid(),
                "started": datetime.now().isoformat()
            }
            os.write(self._fd, json.dumps(lock_data).encode())
            os.close(self._fd)
            self._fd = None
            self.acquired = True
            return True
        except FileExistsError:
            # Another process won the race
            return False
        except OSError:
            return False

    def release(self):
        """Release the lock if we hold it."""
        if self.acquired and self.lock_path.exists():
            try:
                lock_data = json.loads(self.lock_path.read_text())
                if lock_data.get("pid") == os.getpid():
                    self.lock_path.unlink()
            except Exception:
                pass
        self.acquired = False
        if self._fd is not None:
            try:
                os.close(self._fd)
            except Exception:
                pass
            self._fd = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.release()
        return False


GIT_TIMEOUT = 10  # seconds


def is_git_repo(project_path: str) -> bool:
    """Check if a path is inside a git repository."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--git-dir"],
            capture_output=True, text=True, cwd=project_path,
            timeout=GIT_TIMEOUT
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, Exception):
        return False


def get_main_branch(project_path: str) -> Optional[str]:
    """Detect the main branch name (main or master)."""
    if not is_git_repo(project_path):
        return None

    try:
        # Try to get the default branch from remote
        result = subprocess.run(
            ["git", "symbolic-ref", "refs/remotes/origin/HEAD"],
            capture_output=True, text=True, cwd=project_path,
            timeout=GIT_TIMEOUT
        )
        if result.returncode == 0:
            # refs/remotes/origin/main -> main
            return result.stdout.strip().split("/")[-1]

        # Fall back to checking common names
        for name in ["main", "master"]:
            result = subprocess.run(
                ["git", "rev-parse", "--verify", name],
                capture_output=True, text=True, cwd=project_path,
                timeout=GIT_TIMEOUT
            )
            if result.returncode == 0:
                return name

    except subprocess.TimeoutExpired:
        return None
    except Exception:
        pass

    return None


def get_merged_branches(project_path: str, main_branch: str) -> list[str]:
    """Get list of branches that have been merged into main branch."""
    try:
        result = subprocess.run(
            ["git", "branch", "--merged", main_branch],
            capture_output=True, text=True, cwd=project_path,
            timeout=GIT_TIMEOUT
        )
        if result.returncode == 0:
            branches = []
            for line in result.stdout.splitlines():
                branch = line.strip().lstrip("* ")
                if branch and branch != main_branch:
                    branches.append(branch)
            return branches
    except subprocess.TimeoutExpired:
        return []
    except Exception:
        pass
    return []


def consolidate_branch_memories(
    db: MemoryDB,
    source_branch_id: int,
    target_branch_id: int,
    similarity_threshold: float = 0.9
):
    """
    Copy memories from source branch to target branch.

    Deduplicates by checking for similar questions in target.
    """
    source_memories = db.get_branch_memories(source_branch_id)
    target_memories = db.get_branch_memories(target_branch_id)

    # Build set of existing questions in target for deduplication
    target_questions = {m["question"].lower().strip() for m in target_memories}

    copied = 0
    for memory in source_memories:
        question_normalized = memory["question"].lower().strip()

        # Simple deduplication: exact match on normalized question
        # (Could use semantic similarity here with Model2Vec if needed)
        if question_normalized not in target_questions:
            db.copy_memory_to_branch(memory, target_branch_id)
            target_questions.add(question_normalized)
            copied += 1

    return copied


def detect_and_merge_branches(db: MemoryDB, project_id: int, project_path: str) -> dict:
    """
    Detect merged git branches and consolidate their memories.

    Returns dict with merge statistics.
    """
    main_branch = get_main_branch(project_path)
    if not main_branch:
        return {"error": "Could not detect main branch", "merged": 0}

    # Get or create main branch record
    main_branch_id = db.get_or_create_branch(project_id, main_branch)

    # Get branches that git says are merged
    merged_branch_names = get_merged_branches(project_path, main_branch)

    # Get our tracked branches that haven't been marked merged
    unmerged_branches = db.get_unmerged_branches(project_id)
    unmerged_by_name = {b["name"]: b for b in unmerged_branches}

    stats = {
        "main_branch": main_branch,
        "branches_merged": 0,
        "memories_copied": 0
    }

    for branch_name in merged_branch_names:
        if branch_name in unmerged_by_name:
            branch = unmerged_by_name[branch_name]

            # Consolidate memories
            copied = consolidate_branch_memories(
                db,
                source_branch_id=branch["id"],
                target_branch_id=main_branch_id
            )

            # Mark as merged
            db.mark_branch_merged(branch["id"], main_branch_id)

            stats["branches_merged"] += 1
            stats["memories_copied"] += copied

    return stats


def mark_orphaned_sessions(db: MemoryDB, memory_root: Path, timeout_minutes: int = 30) -> list[dict]:
    """
    Find and mark sessions that have gone stale.
    Also cleans up their churn tracking files.

    Returns list of orphaned sessions.
    """
    orphaned = db.get_orphaned_sessions(timeout_minutes)

    tracking_dir = memory_root / "sessions" / "tracking"

    for session in orphaned:
        db.update_session_status(session["session_id"], "orphaned")

        # Clean up churn tracking file
        track_file = tracking_dir / f"{session['session_id']}.jsonl"
        if track_file.exists():
            try:
                track_file.unlink()
            except Exception:
                pass

    return orphaned


def analyze_session_with_haiku(session: dict, db: MemoryDB) -> bool:
    """
    Run Haiku analysis on an orphaned session to extract memories.

    Returns True if analysis was successful.
    """
    log_file = session.get("log_file")
    if not log_file or not Path(log_file).exists():
        return False

    try:
        # Read session log
        log_content = Path(log_file).read_text()

        # Truncate if too long (Haiku context limit)
        max_chars = 50000
        if len(log_content) > max_chars:
            log_content = log_content[:max_chars] + "\n[TRUNCATED]"

        # Run Haiku analysis
        prompt = f"""Analyze this Claude Code session log and extract valuable memories.

SESSION LOG:
{log_content}

Extract:
1. USER PREFERENCES: Any preferences the user expressed (coding style, tools, patterns)
2. RESEARCH FINDINGS: Facts discovered about the codebase worth remembering
3. DECISIONS MADE: Architectural or implementation decisions

Respond with JSON:
{{"memories": [
  {{"question": "What question does this answer?", "answer": "Concise answer", "type": "preference|research|decision"}}
]}}

Only include high-value items that would save time in future sessions.
If nothing valuable, return {{"memories": []}}"""

        result = subprocess.run(
            ["claude", "-p", "--model", "haiku"],
            input=prompt,
            capture_output=True,
            text=True,
            timeout=60
        )

        if result.returncode != 0:
            return False

        # Parse response
        try:
            analysis = json.loads(result.stdout.strip())
            memories = analysis.get("memories", [])

            project_id = session.get("project_id")
            branch_id = session.get("branch_id")

            for mem in memories:
                question = mem.get("question", "").strip()
                answer = mem.get("answer", "").strip()
                mem_type = mem.get("type", "general")

                if question and answer:
                    # Check for duplicate
                    existing = db.search_exact(project_id, question)
                    if not existing:
                        db.add_memory(
                            project_id=project_id,
                            question=question,
                            answer=answer,
                            memory_type=mem_type,
                            source="analysis",
                            branch_id=branch_id
                        )

            # Mark session as analyzed
            db.update_session_status(session["session_id"], "analyzed")
            return True

        except json.JSONDecodeError:
            return False

    except subprocess.TimeoutExpired:
        return False
    except Exception:
        return False


def log_cleanup_error(memory_root: Path, context: str, error: Exception):
    """Log cleanup errors to a file."""
    error_log = memory_root / "cleanup_errors.log"
    try:
        with open(error_log, "a") as f:
            f.write(f"{datetime.now().isoformat()} [{context}] {type(error).__name__}: {error}\n")
    except Exception:
        pass


def run_cleanup(
    memory_root: Path,
    db: MemoryDB,
    config: dict,
    project_path: Optional[str] = None,
    project_id: Optional[int] = None
) -> dict:
    """
    Run full cleanup process.

    Should be called from SessionStart in a background process.
    """
    lock_path = memory_root / ".cleanup.lock"
    lock = CleanupLock(lock_path)

    if not lock.acquire():
        return {"skipped": True, "reason": "Another cleanup in progress"}

    try:
        results = {
            "orphaned_sessions": [],
            "branch_merges": {},
            "haiku_analyzed": 0,
            "errors": []
        }

        timeout_minutes = config.get("orphan_timeout_minutes", 30)

        # 1. Mark orphaned sessions and clean up tracking files
        try:
            orphaned = mark_orphaned_sessions(db, memory_root, timeout_minutes)
            results["orphaned_sessions"] = [s["session_id"] for s in orphaned]
        except Exception as e:
            log_cleanup_error(memory_root, "mark_orphaned_sessions", e)
            results["errors"].append(f"orphan_detection: {e}")
            orphaned = []

        # 2. Optionally analyze orphaned sessions with Haiku
        if config.get("auto_analyze_orphaned", False):
            for session in orphaned:
                try:
                    if analyze_session_with_haiku(session, db):
                        results["haiku_analyzed"] += 1
                except Exception as e:
                    log_cleanup_error(memory_root, f"haiku_analysis:{session.get('session_id')}", e)
                    results["errors"].append(f"haiku:{session.get('session_id')}: {e}")

        # 3. Detect and handle branch merges (if we have project context)
        if project_path and project_id:
            try:
                merge_stats = detect_and_merge_branches(db, project_id, project_path)
                results["branch_merges"] = merge_stats
            except Exception as e:
                log_cleanup_error(memory_root, "branch_merge", e)
                results["errors"].append(f"branch_merge: {e}")

        return results

    except Exception as e:
        log_cleanup_error(memory_root, "run_cleanup", e)
        return {"error": str(e)}

    finally:
        lock.release()


def spawn_cleanup_background(
    memory_root: Path,
    db_path: Path,
    config: dict,
    project_path: Optional[str] = None,
    project_id: Optional[int] = None
):
    """
    Spawn cleanup as a fully detached background process.

    This is called from SessionStart hook to not block the session.
    Uses subprocess with double-fork pattern to fully detach from parent.
    """
    # Serialize config to pass to subprocess
    config_json = json.dumps(config)

    # Python code to run in subprocess
    cleanup_script = f'''
import sys
sys.path.insert(0, {repr(str(SCRIPT_DIR / "lib"))})
from db import MemoryDB
from pathlib import Path
import json

# Double-fork to fully detach
import os
if os.fork() > 0:
    os._exit(0)
os.setsid()
if os.fork() > 0:
    os._exit(0)

# Now fully detached, run cleanup
from cleanup import run_cleanup
db = MemoryDB(Path({repr(str(db_path))}))
db.init_schema()
config = json.loads({repr(config_json)})
run_cleanup(
    Path({repr(str(memory_root))}),
    db,
    config,
    {repr(project_path)},
    {repr(project_id)}
)
'''

    # Spawn detached subprocess
    subprocess.Popen(
        [sys.executable, "-c", cleanup_script],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        start_new_session=True
    )
    # Parent returns immediately, cleanup continues in background
