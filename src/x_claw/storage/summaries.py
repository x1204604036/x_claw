from __future__ import annotations

from typing import Any

from .database import Database
from .time import utc_now


class SummaryStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    def get(self, session_id: str) -> dict[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM session_summaries WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return dict(row) if row else None

    def upsert(
        self,
        session_id: str,
        content: str,
        covered_message_id: int,
        *,
        method: str = "extractive-v1",
    ) -> None:
        now = utc_now()
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO session_summaries(
                    session_id, content, covered_message_id, method,
                    version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    content = excluded.content,
                    covered_message_id = excluded.covered_message_id,
                    method = excluded.method,
                    version = session_summaries.version + 1,
                    updated_at = excluded.updated_at
                WHERE excluded.covered_message_id > session_summaries.covered_message_id
                """,
                (session_id, content, covered_message_id, method, now, now),
            )

