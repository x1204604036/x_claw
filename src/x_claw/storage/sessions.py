from __future__ import annotations

import json
import uuid
from typing import Any

from ..core.models import Message, ToolCall
from .database import Database
from .time import utc_now


class SessionStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    def ensure(self, session_id: str | None = None, *, title: str | None = None) -> str:
        session_id = session_id or uuid.uuid4().hex
        now = utc_now()
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO sessions(id, title, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at
                """,
                (session_id, title, now, now),
            )
        return session_id

    def create(self, *, title: str | None = None) -> str:
        return self.ensure(title=title)

    def fork(
        self,
        source_session_id: str,
        *,
        title: str | None = None,
        up_to_message_id: int | None = None,
    ) -> str:
        fork_id = uuid.uuid4().hex
        now = utc_now()
        with self.database.connect() as connection:
            source = connection.execute(
                "SELECT title FROM sessions WHERE id = ?",
                (source_session_id,),
            ).fetchone()
            if source is None:
                raise KeyError(f"Session 不存在: {source_session_id}")
            fork_title = title or f"Fork: {source['title'] or source_session_id[:8]}"
            connection.execute(
                "INSERT INTO sessions(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (fork_id, fork_title, now, now),
            )
            condition = "session_id = ? AND (run_id IS NULL OR run_id IN (SELECT id FROM runs WHERE status = 'completed'))"
            parameters: list[Any] = [source_session_id]
            if up_to_message_id is not None:
                condition += " AND id <= ?"
                parameters.append(up_to_message_id)
            rows = connection.execute(
                f"SELECT * FROM messages WHERE {condition} ORDER BY id",
                parameters,
            ).fetchall()
            pending = set()
            for row in rows:
                if row['role'] == 'assistant':
                    pending.update(call['id'] for call in json.loads(row['tool_calls_json']))
                elif row['role'] == 'tool':
                    pending.discard(row['tool_call_id'])
            if pending:
                raise ValueError('不能在尚未完成的 Tool Call 处分叉会话')
            connection.executemany(
                """
                INSERT INTO messages(
                    session_id, run_id, step, role, content, tool_calls_json,
                    tool_call_id, name, created_at
                ) VALUES (?, NULL, NULL, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        fork_id,
                        row["role"],
                        row["content"],
                        row["tool_calls_json"],
                        row["tool_call_id"],
                        row["name"],
                        now,
                    )
                    for row in rows
                ],
            )
        return fork_id

    def exists(self, session_id: str) -> bool:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
        return row is not None

    def get_history(self, session_id: str, *, limit: int | None = None) -> list[Message]:
        return self._messages(self.history_rows(session_id, limit=limit))

    def history_rows(self, session_id: str, *, limit: int | None = None) -> list[dict[str, Any]]:
        condition = "m.session_id = ? AND (m.run_id IS NULL OR r.status = 'completed')"
        with self.database.connect() as connection:
            # Locate a bounded tail, then extend to the beginning of its user turn.
            cutoff = None
            if limit is not None:
                row = connection.execute(f'SELECT m.id FROM messages m LEFT JOIN runs r ON r.id=m.run_id WHERE {condition} ORDER BY m.id DESC LIMIT 1 OFFSET ?', (session_id, max(0, limit - 1))).fetchone()
                if row:
                    start = connection.execute(f"SELECT m.id FROM messages m LEFT JOIN runs r ON r.id=m.run_id WHERE {condition} AND m.id <= ? AND m.role='user' ORDER BY m.id DESC LIMIT 1", (session_id, row['id'])).fetchone()
                    cutoff = start['id'] if start else None
            rows = connection.execute(f"SELECT m.* FROM messages m LEFT JOIN runs r ON r.id=m.run_id WHERE {condition}" + (' AND m.id >= ?' if cutoff else '') + ' ORDER BY m.id', (session_id, cutoff) if cutoff else (session_id,)).fetchall()
        return [dict(row) for row in rows]

    def message_page(self, session_id: str, *, limit: int = 50, before_id: int | None = None, visible_only: bool = False) -> list[dict[str, Any]]:
        condition = 'm.session_id = ?'
        values = [session_id]
        if before_id is not None:
            condition += ' AND m.id < ?'
            values.append(before_id)
        if visible_only:
            condition += " AND m.role IN ('user', 'assistant')"
        with self.database.connect() as connection:
            rows = connection.execute(f'SELECT m.*, r.status AS run_status FROM messages m LEFT JOIN runs r ON r.id=m.run_id WHERE {condition} ORDER BY m.id DESC LIMIT ?', (*values, max(1, min(limit, 500)))).fetchall()
        return [dict(row) for row in reversed(rows)]

    def append_message(
        self,
        session_id: str,
        message: Message,
        *,
        run_id: str | None,
        step: int | None,
    ) -> None:
        tool_calls_json = json.dumps(
            [
                {"id": call.id, "name": call.name, "arguments": call.arguments}
                for call in message.tool_calls
            ],
            ensure_ascii=False,
        )
        now = utc_now()
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO messages(
                    session_id, run_id, step, role, content, tool_calls_json,
                    tool_call_id, name, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    run_id,
                    step,
                    message.role,
                    message.content,
                    tool_calls_json,
                    message.tool_call_id,
                    message.name,
                    now,
                ),
            )
            connection.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (now, session_id),
            )

    def get_messages(self, session_id: str) -> list[Message]:
        rows = self.message_rows(session_id)
        return self._messages(rows)

    @staticmethod
    def _messages(rows) -> list[Message]:
        return [
            Message(
                role=row["role"],
                content=row["content"],
                tool_calls=[ToolCall(**call) for call in json.loads(row["tool_calls_json"])],
                tool_call_id=row["tool_call_id"],
                name=row["name"],
            )
            for row in rows
        ]

    def message_rows(self, session_id: str) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM messages WHERE session_id = ? ORDER BY id",
                (session_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def last_message_id(self, run_id: str, *, role: str | None = None) -> int | None:
        query = "SELECT id FROM messages WHERE run_id = ?"
        parameters: list[Any] = [run_id]
        if role is not None:
            query += " AND role = ?"
            parameters.append(role)
        query += " ORDER BY id DESC LIMIT 1"
        with self.database.connect() as connection:
            row = connection.execute(query, parameters).fetchone()
        return int(row["id"]) if row else None

    def list(self) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT s.*, COUNT(m.id) AS message_count
                FROM sessions s
                LEFT JOIN messages m ON m.session_id = s.id
                GROUP BY s.id
                ORDER BY s.updated_at DESC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def rename(self, session_id: str, title: str) -> dict[str, Any]:
        normalized = title.strip()
        if not normalized:
            raise ValueError("Session 标题不能为空")
        if len(normalized) > 120:
            raise ValueError("Session 标题不能超过 120 个字符")
        now = utc_now()
        with self.database.connect() as connection:
            cursor = connection.execute(
                "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
                (normalized, now, session_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Session 不存在: {session_id}")
            row = connection.execute(
                "SELECT * FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
        return dict(row)
