"""
Database operations for Claude Memory.

Handles SQLite with FTS5 for full-text search.
"""

import json
import sqlite3
from pathlib import Path
from datetime import datetime
from typing import Optional


class MemoryDB:
    """SQLite database for memory storage."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        """Get database connection with WAL mode for concurrent access."""
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        # Enable WAL mode for better concurrent access from multiple processes
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")  # 30 second timeout
        return conn

    def init_schema(self):
        """Initialize database schema."""
        conn = self._connect()
        cursor = conn.cursor()

        # Projects table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT,
                git_remote TEXT UNIQUE,
                local_path TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Branches table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS branches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER REFERENCES projects(id),
                name TEXT NOT NULL,
                parent_branch_id INTEGER REFERENCES branches(id),
                is_merged BOOLEAN DEFAULT FALSE,
                merged_into_branch_id INTEGER REFERENCES branches(id),
                merged_at TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(project_id, name)
            )
        """)

        # Memories table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id INTEGER REFERENCES projects(id),
                branch_id INTEGER REFERENCES branches(id),
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                type TEXT DEFAULT 'general',
                file_refs TEXT,
                source TEXT,
                times_accessed INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # FTS5 for full-text search
        cursor.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                question,
                answer,
                content='memories',
                content_rowid='id'
            )
        """)

        # Triggers to keep FTS in sync
        cursor.execute("""
            CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                INSERT INTO memory_fts(rowid, question, answer)
                VALUES (new.id, new.question, new.answer);
            END
        """)

        cursor.execute("""
            CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
                INSERT INTO memory_fts(memory_fts, rowid, question, answer)
                VALUES ('delete', old.id, old.question, old.answer);
            END
        """)

        cursor.execute("""
            CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
                INSERT INTO memory_fts(memory_fts, rowid, question, answer)
                VALUES ('delete', old.id, old.question, old.answer);
                INSERT INTO memory_fts(rowid, question, answer)
                VALUES (new.id, new.question, new.answer);
            END
        """)

        # Session logs table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS session_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT UNIQUE,
                project_id INTEGER REFERENCES projects(id),
                branch_id INTEGER REFERENCES branches(id),
                transcript TEXT,
                tool_calls TEXT,
                churn_detected BOOLEAN DEFAULT FALSE,
                status TEXT DEFAULT 'active',
                last_activity TIMESTAMP,
                log_file TEXT,
                started_at TIMESTAMP,
                ended_at TIMESTAMP
            )
        """)

        # Migration: add status and last_activity columns if missing
        cursor.execute("PRAGMA table_info(session_logs)")
        columns = {row[1] for row in cursor.fetchall()}
        if 'status' not in columns:
            cursor.execute("ALTER TABLE session_logs ADD COLUMN status TEXT DEFAULT 'active'")
        if 'last_activity' not in columns:
            cursor.execute("ALTER TABLE session_logs ADD COLUMN last_activity TIMESTAMP")
        if 'log_file' not in columns:
            cursor.execute("ALTER TABLE session_logs ADD COLUMN log_file TEXT")

        # Churn patterns table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS churn_patterns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT REFERENCES session_logs(session_id),
                pattern_type TEXT,
                pattern_data TEXT,
                detected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Indexes
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_memories_project ON memories(project_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_memories_branch ON memories(branch_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_branches_project ON branches(project_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_session_status ON session_logs(status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_session_activity ON session_logs(last_activity)")

        conn.commit()
        conn.close()

    def get_or_create_project(self, git_remote: Optional[str], local_path: str) -> int:
        """Get or create a project, return its ID."""
        conn = self._connect()
        cursor = conn.cursor()

        # Try to find by git_remote first
        if git_remote:
            cursor.execute("SELECT id FROM projects WHERE git_remote = ?", (git_remote,))
            row = cursor.fetchone()
            if row:
                # Update local_path if changed
                cursor.execute(
                    "UPDATE projects SET local_path = ?, updated_at = ? WHERE id = ?",
                    (local_path, datetime.now().isoformat(), row["id"])
                )
                conn.commit()
                conn.close()
                return row["id"]

        # Try to find by local_path
        cursor.execute("SELECT id FROM projects WHERE local_path = ?", (local_path,))
        row = cursor.fetchone()
        if row:
            conn.close()
            return row["id"]

        # Create new project
        name = Path(local_path).name
        cursor.execute(
            "INSERT INTO projects (name, git_remote, local_path) VALUES (?, ?, ?)",
            (name, git_remote, local_path)
        )
        project_id = cursor.lastrowid
        conn.commit()
        conn.close()
        return project_id

    def get_or_create_branch(self, project_id: int, branch_name: str) -> int:
        """Get or create a branch, return its ID."""
        conn = self._connect()
        cursor = conn.cursor()

        cursor.execute(
            "SELECT id FROM branches WHERE project_id = ? AND name = ?",
            (project_id, branch_name)
        )
        row = cursor.fetchone()
        if row:
            conn.close()
            return row["id"]

        # Create new branch
        cursor.execute(
            "INSERT INTO branches (project_id, name) VALUES (?, ?)",
            (project_id, branch_name)
        )
        branch_id = cursor.lastrowid
        conn.commit()
        conn.close()
        return branch_id

    def add_memory(
        self,
        project_id: int,
        question: str,
        answer: str,
        memory_type: str = "general",
        source: str = "claude",
        file_refs: Optional[list] = None,
        branch_id: Optional[int] = None
    ) -> int:
        """Add a memory entry."""
        conn = self._connect()
        cursor = conn.cursor()

        file_refs_json = json.dumps(file_refs) if file_refs else None

        cursor.execute("""
            INSERT INTO memories (project_id, branch_id, question, answer, type, source, file_refs)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (project_id, branch_id, question, answer, memory_type, source, file_refs_json))

        memory_id = cursor.lastrowid
        conn.commit()
        conn.close()
        return memory_id

    def search_fts(self, query: str, project_id: int, limit: int = 20) -> list[dict]:
        """Search memories using FTS5."""
        conn = self._connect()
        cursor = conn.cursor()

        # Escape special FTS5 characters and create query
        # Use simple word matching with OR
        words = query.split()
        fts_query = " OR ".join(f'"{w}"' for w in words if w)

        if not fts_query:
            conn.close()
            return []

        try:
            cursor.execute("""
                SELECT m.id, m.question, m.answer, m.type, m.source, m.file_refs,
                       m.times_accessed, m.created_at,
                       bm25(memory_fts) as bm25_score
                FROM memory_fts f
                JOIN memories m ON f.rowid = m.id
                WHERE memory_fts MATCH ?
                  AND m.project_id = ?
                ORDER BY bm25_score
                LIMIT ?
            """, (fts_query, project_id, limit))

            results = []
            for row in cursor.fetchall():
                results.append({
                    "id": row["id"],
                    "question": row["question"],
                    "answer": row["answer"],
                    "type": row["type"],
                    "source": row["source"],
                    "file_refs": row["file_refs"],
                    "times_accessed": row["times_accessed"],
                    "created_at": row["created_at"],
                    "bm25_score": row["bm25_score"]
                })

            conn.close()
            return results

        except sqlite3.OperationalError:
            # FTS query failed, return empty
            conn.close()
            return []

    def get_all_memories(self, project_id: int, limit: int = 100) -> list[dict]:
        """Get all memories for a project."""
        conn = self._connect()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT id, question, answer, type, source, file_refs,
                   times_accessed, created_at
            FROM memories
            WHERE project_id = ?
            ORDER BY created_at DESC
            LIMIT ?
        """, (project_id, limit))

        results = []
        for row in cursor.fetchall():
            results.append({
                "id": row["id"],
                "question": row["question"],
                "answer": row["answer"],
                "type": row["type"],
                "source": row["source"],
                "file_refs": row["file_refs"],
                "times_accessed": row["times_accessed"],
                "created_at": row["created_at"]
            })

        conn.close()
        return results

    def increment_access(self, memory_id: int):
        """Increment access count for a memory."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE memories SET times_accessed = times_accessed + 1 WHERE id = ?",
            (memory_id,)
        )
        conn.commit()
        conn.close()

    def search_exact(self, project_id: int, question: str) -> Optional[dict]:
        """Find exact match for a question."""
        conn = self._connect()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT id, question, answer, type, source, file_refs, created_at
            FROM memories
            WHERE project_id = ? AND question = ?
            LIMIT 1
        """, (project_id, question))

        row = cursor.fetchone()
        conn.close()

        if row:
            return {
                "id": row["id"],
                "question": row["question"],
                "answer": row["answer"],
                "type": row["type"],
                "source": row["source"],
                "file_refs": row["file_refs"],
                "created_at": row["created_at"]
            }
        return None

    # =========================================================================
    # Session Management
    # =========================================================================

    def create_or_resume_session(
        self,
        session_id: str,
        project_id: int,
        branch_id: Optional[int] = None,
        log_file: Optional[str] = None
    ) -> tuple[int, bool]:
        """
        Create a new session or resume an existing one.

        Returns (session_db_id, is_resumed).
        If session exists with status='idle', resumes it instead of overwriting.
        """
        conn = self._connect()
        cursor = conn.cursor()
        now = datetime.now().isoformat()

        # Check if session exists
        cursor.execute(
            "SELECT id, status, log_file FROM session_logs WHERE session_id = ?",
            (session_id,)
        )
        existing = cursor.fetchone()

        if existing:
            # Session exists - resume it
            session_db_id = existing["id"]
            # Update to active, preserve original log_file if not provided
            actual_log_file = log_file or existing["log_file"]
            cursor.execute("""
                UPDATE session_logs
                SET status = 'active', last_activity = ?, log_file = ?
                WHERE session_id = ?
            """, (now, actual_log_file, session_id))
            conn.commit()
            conn.close()
            return session_db_id, True
        else:
            # New session
            cursor.execute("""
                INSERT INTO session_logs
                (session_id, project_id, branch_id, status, last_activity, log_file, started_at)
                VALUES (?, ?, ?, 'active', ?, ?, ?)
            """, (session_id, project_id, branch_id, now, log_file, now))
            session_db_id = cursor.lastrowid
            conn.commit()
            conn.close()
            return session_db_id, False

    def create_session(
        self,
        session_id: str,
        project_id: int,
        branch_id: Optional[int] = None,
        log_file: Optional[str] = None
    ) -> int:
        """Create a new session entry with status='active'. Wrapper for backwards compat."""
        session_db_id, _ = self.create_or_resume_session(session_id, project_id, branch_id, log_file)
        return session_db_id

    def update_session_activity(self, session_id: str):
        """Update last_activity timestamp for a session."""
        conn = self._connect()
        cursor = conn.cursor()
        now = datetime.now().isoformat()

        cursor.execute(
            "UPDATE session_logs SET last_activity = ? WHERE session_id = ?",
            (now, session_id)
        )
        conn.commit()
        conn.close()

    def update_session_status(self, session_id: str, status: str):
        """Update session status (active, idle, orphaned, analyzed)."""
        conn = self._connect()
        cursor = conn.cursor()
        now = datetime.now().isoformat()

        updates = {"status": status, "last_activity": now}
        if status in ('orphaned', 'analyzed'):
            cursor.execute(
                "UPDATE session_logs SET status = ?, ended_at = ? WHERE session_id = ?",
                (status, now, session_id)
            )
        else:
            cursor.execute(
                "UPDATE session_logs SET status = ?, last_activity = ? WHERE session_id = ?",
                (status, now, session_id)
            )
        conn.commit()
        conn.close()

    def get_session(self, session_id: str) -> Optional[dict]:
        """Get session by ID."""
        conn = self._connect()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT id, session_id, project_id, branch_id, status, last_activity,
                   log_file, started_at, ended_at
            FROM session_logs WHERE session_id = ?
        """, (session_id,))

        row = cursor.fetchone()
        conn.close()

        if row:
            return {
                "id": row["id"],
                "session_id": row["session_id"],
                "project_id": row["project_id"],
                "branch_id": row["branch_id"],
                "status": row["status"],
                "last_activity": row["last_activity"],
                "log_file": row["log_file"],
                "started_at": row["started_at"],
                "ended_at": row["ended_at"]
            }
        return None

    def get_orphaned_sessions(self, timeout_minutes: int = 30) -> list[dict]:
        """Get sessions that are active but have no recent activity."""
        conn = self._connect()
        cursor = conn.cursor()

        # Calculate cutoff time
        from datetime import timedelta
        cutoff = (datetime.now() - timedelta(minutes=timeout_minutes)).isoformat()

        cursor.execute("""
            SELECT id, session_id, project_id, branch_id, status, last_activity,
                   log_file, started_at
            FROM session_logs
            WHERE status IN ('active', 'idle')
              AND last_activity < ?
        """, (cutoff,))

        results = []
        for row in cursor.fetchall():
            results.append({
                "id": row["id"],
                "session_id": row["session_id"],
                "project_id": row["project_id"],
                "branch_id": row["branch_id"],
                "status": row["status"],
                "last_activity": row["last_activity"],
                "log_file": row["log_file"],
                "started_at": row["started_at"]
            })

        conn.close()
        return results

    # =========================================================================
    # Branch Merge Management
    # =========================================================================

    def get_branch(self, project_id: int, branch_name: str) -> Optional[dict]:
        """Get branch by project and name."""
        conn = self._connect()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT id, project_id, name, parent_branch_id, is_merged,
                   merged_into_branch_id, merged_at, created_at
            FROM branches
            WHERE project_id = ? AND name = ?
        """, (project_id, branch_name))

        row = cursor.fetchone()
        conn.close()

        if row:
            return {
                "id": row["id"],
                "project_id": row["project_id"],
                "name": row["name"],
                "parent_branch_id": row["parent_branch_id"],
                "is_merged": bool(row["is_merged"]),
                "merged_into_branch_id": row["merged_into_branch_id"],
                "merged_at": row["merged_at"],
                "created_at": row["created_at"]
            }
        return None

    def get_unmerged_branches(self, project_id: int) -> list[dict]:
        """Get all branches for a project that haven't been marked as merged."""
        conn = self._connect()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT id, project_id, name, parent_branch_id, is_merged, created_at
            FROM branches
            WHERE project_id = ? AND (is_merged = FALSE OR is_merged IS NULL)
        """, (project_id,))

        results = []
        for row in cursor.fetchall():
            results.append({
                "id": row["id"],
                "project_id": row["project_id"],
                "name": row["name"],
                "parent_branch_id": row["parent_branch_id"],
                "is_merged": bool(row["is_merged"]) if row["is_merged"] is not None else False,
                "created_at": row["created_at"]
            })

        conn.close()
        return results

    def mark_branch_merged(self, branch_id: int, merged_into_branch_id: int):
        """Mark a branch as merged into another branch."""
        conn = self._connect()
        cursor = conn.cursor()
        now = datetime.now().isoformat()

        cursor.execute("""
            UPDATE branches
            SET is_merged = TRUE, merged_into_branch_id = ?, merged_at = ?
            WHERE id = ?
        """, (merged_into_branch_id, now, branch_id))

        conn.commit()
        conn.close()

    def get_branch_memories(self, branch_id: int) -> list[dict]:
        """Get all memories for a specific branch."""
        conn = self._connect()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT id, project_id, branch_id, question, answer, type, source,
                   file_refs, times_accessed, created_at
            FROM memories
            WHERE branch_id = ?
        """, (branch_id,))

        results = []
        for row in cursor.fetchall():
            results.append({
                "id": row["id"],
                "project_id": row["project_id"],
                "branch_id": row["branch_id"],
                "question": row["question"],
                "answer": row["answer"],
                "type": row["type"],
                "source": row["source"],
                "file_refs": row["file_refs"],
                "times_accessed": row["times_accessed"],
                "created_at": row["created_at"]
            })

        conn.close()
        return results

    def copy_memory_to_branch(self, memory: dict, target_branch_id: int) -> int:
        """Copy a memory to a different branch (for merge consolidation)."""
        conn = self._connect()
        cursor = conn.cursor()

        cursor.execute("""
            INSERT INTO memories
            (project_id, branch_id, question, answer, type, source, file_refs, times_accessed)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            memory["project_id"],
            target_branch_id,
            memory["question"],
            memory["answer"],
            memory["type"],
            memory["source"],
            memory["file_refs"],
            memory.get("times_accessed", 0)
        ))

        memory_id = cursor.lastrowid
        conn.commit()
        conn.close()
        return memory_id

    def get_project_by_id(self, project_id: int) -> Optional[dict]:
        """Get project by ID."""
        conn = self._connect()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT id, name, git_remote, local_path, created_at, updated_at
            FROM projects WHERE id = ?
        """, (project_id,))

        row = cursor.fetchone()
        conn.close()

        if row:
            return {
                "id": row["id"],
                "name": row["name"],
                "git_remote": row["git_remote"],
                "local_path": row["local_path"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"]
            }
        return None
