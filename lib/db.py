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
        """Get database connection."""
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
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
                started_at TIMESTAMP,
                ended_at TIMESTAMP
            )
        """)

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
