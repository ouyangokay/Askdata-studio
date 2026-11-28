from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Lock
from typing import Any

from ..security import AuthService


class SessionArchive:
    """持久化保存完整会话轮次和摘要状态。"""

    def __init__(self, path: Path, *, enabled: bool = True) -> None:
        self.path = path
        self.enabled = enabled
        self._lock = Lock()
        if enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._initialize()

    def save_turn(
        self,
        task_id: str,
        session_id: str,
        query: str,
        workspace: dict[str, Any],
        result: dict[str, Any],
        user_id: str | None = None,
    ) -> None:
        if not self.enabled:
            return
        with self._lock, closing(self._connect()) as connection, connection:
            connection.execute(
                """
                INSERT INTO session_turns (
                    task_id, session_id, query, workspace_json, result_json
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    query = excluded.query,
                    workspace_json = excluded.workspace_json,
                    result_json = excluded.result_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    task_id,
                    session_id,
                    query,
                    json.dumps(workspace, ensure_ascii=False),
                    json.dumps(result, ensure_ascii=False),
                ),
            )
            if user_id is not None:
                connection.execute(
                    """INSERT INTO session_metadata
                    (session_id, user_id, title, workspace_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT(session_id) DO UPDATE SET
                        workspace_json = excluded.workspace_json,
                        updated_at = excluded.updated_at
                    WHERE session_metadata.user_id = excluded.user_id""",
                    (session_id, user_id, query[:18], json.dumps(workspace, ensure_ascii=False)),
                )

    def load_turns(self) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        with self._lock, closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT task_id, session_id, query, workspace_json, result_json
                FROM session_turns
                ORDER BY created_at, rowid
                """
            ).fetchall()
        return [
            {
                "task_id": row[0],
                "session_id": row[1],
                "query": row[2],
                "workspace": json.loads(row[3]),
                "result": json.loads(row[4]),
            }
            for row in rows
        ]

    def save_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        task_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if not self.enabled:
            return
        with self._lock, closing(self._connect()) as connection, connection:
            connection.execute(
                """
                INSERT INTO session_messages (
                    session_id, task_id, role, content, metadata_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    task_id,
                    role,
                    content,
                    json.dumps(metadata or {}, ensure_ascii=False),
                ),
            )

    def load_messages(self, session_id: str) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        with self._lock, closing(self._connect()) as connection, connection:
            rows = connection.execute(
                """
                SELECT task_id, role, content, metadata_json
                FROM session_messages
                WHERE session_id = ?
                ORDER BY message_id
                """,
                (session_id,),
            ).fetchall()
        return [
            {
                "task_id": row[0],
                "role": row[1],
                "content": row[2],
                "metadata": json.loads(row[3]),
            }
            for row in rows
        ]

    def save_summary(
        self, session_id: str, summary: str, summarized_ids: set[str]
    ) -> None:
        if not self.enabled:
            return
        with self._lock, closing(self._connect()) as connection, connection:
            connection.execute(
                """
                INSERT INTO session_summaries (
                    session_id, summary, summarized_ids_json
                ) VALUES (?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    summary = excluded.summary,
                    summarized_ids_json = excluded.summarized_ids_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (
                    session_id,
                    summary,
                    json.dumps(sorted(summarized_ids), ensure_ascii=False),
                ),
            )

    def load_summaries(self) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        with self._lock, closing(self._connect()) as connection, connection:
            rows = connection.execute(
                "SELECT session_id, summary, summarized_ids_json FROM session_summaries"
            ).fetchall()
        return [
            {
                "session_id": row[0],
                "summary": row[1],
                "summarized_ids": set(json.loads(row[2])),
            }
            for row in rows
        ]

    def conversation_summaries(self, user_id: str) -> list[dict[str, str]]:
        if not self.enabled:
            raise RuntimeError("会话归档未启用")
        with self._lock, closing(self._connect()) as connection:
            rows = connection.execute(
                """SELECT session_id, title, updated_at FROM session_metadata
                WHERE user_id = ? ORDER BY updated_at DESC, session_id DESC""",
                (user_id,),
            ).fetchall()
        prefix = user_id + ":"
        return [{"id": session_id[len(prefix):], "title": title,
                 "updatedAt": updated.replace(" ", "T") + "Z"}
                for session_id, title, updated in rows if session_id.startswith(prefix)]

    def conversation_detail(self, user_id: str, session_id: str) -> dict[str, Any] | None:
        if not self.enabled:
            raise RuntimeError("会话归档未启用")
        if not session_id or ":" in session_id:
            return None
        scoped_id = f"{user_id}:{session_id}"
        with self._lock, closing(self._connect()) as connection:
            # Read metadata and turns from one SQLite snapshot.
            connection.execute("BEGIN")
            metadata = connection.execute(
                """SELECT title, workspace_json, updated_at FROM session_metadata
                   WHERE session_id = ? AND user_id = ?""",
                (scoped_id, user_id),
            ).fetchone()
            if metadata is None:
                return None
            rows = connection.execute(
                """SELECT query, result_json FROM session_turns
                   WHERE session_id = ? ORDER BY created_at, rowid""",
                (scoped_id,),
            ).fetchall()
        title, workspace, updated = metadata
        return {
            "id": session_id,
            "title": title,
            "updatedAt": updated.replace(" ", "T") + "Z",
            "workspace": json.loads(workspace),
            "turns": [{"query": query, "result": json.loads(result)} for query, result in rows],
        }

    def save_workspace(self, user_id: str, session_id: str, workspace: dict[str, Any]) -> bool:
        if not self.enabled:
            raise RuntimeError("会话归档未启用")
        if not session_id or ":" in session_id:
            return False
        with self._lock, closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                """UPDATE session_metadata SET workspace_json = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE session_id = ? AND user_id = ?""",
                (json.dumps(workspace, ensure_ascii=False), f"{user_id}:{session_id}", user_id),
            )
            return cursor.rowcount > 0

    def delete_conversation(self, session_id: str) -> bool:
        if not self.enabled:
            raise RuntimeError("会话归档未启用")
        with self._lock, closing(self._connect()) as connection, connection:
            deleted = connection.execute("DELETE FROM session_turns WHERE session_id = ?", (session_id,)).rowcount
            connection.execute("DELETE FROM session_messages WHERE session_id = ?", (session_id,))
            connection.execute("DELETE FROM session_summaries WHERE session_id = ?", (session_id,))
            connection.execute("DELETE FROM session_metadata WHERE session_id = ?", (session_id,))
        return bool(deleted)

    def _initialize(self) -> None:
        with closing(self._connect()) as connection, connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS session_turns (
                    task_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    query TEXT NOT NULL,
                    workspace_json TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_session_turns_session
                    ON session_turns(session_id, created_at);

                CREATE TABLE IF NOT EXISTS session_messages (
                    message_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    task_id TEXT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_session_messages_session
                    ON session_messages(session_id, message_id);

                CREATE TABLE IF NOT EXISTS session_summaries (
                    session_id TEXT PRIMARY KEY,
                    summary TEXT NOT NULL,
                    summarized_ids_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                """
            )

            self._migrate_metadata(connection)

    @staticmethod
    def _migrate_metadata(connection: sqlite3.Connection) -> None:
        user_ids = {account["user"].user_id for account in AuthService.ACCOUNTS.values()}
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""CREATE TABLE IF NOT EXISTS session_metadata (
                session_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, title TEXT NOT NULL,
                workspace_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            rows = connection.execute("""SELECT session_id, query, workspace_json, created_at, updated_at
                FROM session_turns ORDER BY created_at, rowid""").fetchall()
            sessions: dict[str, dict[str, str]] = {}
            for session_id, query, workspace, created_at, updated_at in rows:
                user_id, separator, local_id = session_id.partition(":")
                if not separator or user_id not in user_ids or not local_id or ":" in local_id:
                    continue
                item = sessions.setdefault(session_id, {"user_id": user_id, "title": query[:18],
                    "created_at": created_at, "workspace": workspace, "updated_at": updated_at})
                item["workspace"] = workspace
                item["updated_at"] = max(item["updated_at"], updated_at)
            connection.executemany("""INSERT OR IGNORE INTO session_metadata
                (session_id, user_id, title, workspace_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)""", [(session_id, item["user_id"], item["title"],
                item["workspace"], item["created_at"], item["updated_at"]) for session_id, item in sessions.items()])

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)
