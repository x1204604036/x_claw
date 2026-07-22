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
