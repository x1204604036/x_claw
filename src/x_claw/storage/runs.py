from __future__ import annotations

import json
import uuid
from typing import Any

from .database import Database
from .time import utc_now


class RunStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    def start(
        self,
        session_id: str,
        provider: str,
        model: str,
        *,
        parent_run_id: str | None = None,
        root_run_id: str | None = None,
        task_id: str | None = None,
        agent_name: str | None = None,
    ) -> str:
        run_id = uuid.uuid4().hex
        root_run_id = root_run_id or run_id
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO runs(
                    id, session_id, provider, model, status, started_at,
                    parent_run_id, root_run_id, task_id, agent_name
                ) VALUES (?, ?, ?, ?, 'running', ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    session_id,
                    provider,
                    model,
                    utc_now(),
                    parent_run_id,
                    root_run_id,
                    task_id,
                    agent_name,
                ),
            )
        return run_id

    def finish(self, run_id: str, *, status: str, error: str | None = None) -> None:
        with self.database.connect() as connection:
            connection.execute(
                "UPDATE runs SET status = ?, error = ?, ended_at = ? WHERE id = ?",
                (status, error, utc_now(), run_id),
            )

    def add_event(
        self,
        run_id: str,
        session_id: str,
        event_type: str,
        payload: dict[str, Any],
        *,
        step: int | None,
        created_at: str,
    ) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO run_events(
                    run_id, session_id, step, event_type, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    session_id,
                    step,
                    event_type,
                    json.dumps(payload, ensure_ascii=False, default=str),
                    created_at,
                ),
            )

    def get(self, run_id: str) -> dict[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def events(self, run_id: str) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM run_events WHERE run_id = ? ORDER BY id",
                (run_id,),
            ).fetchall()
        events = []
        for row in rows:
            event = dict(row)
            event["payload"] = json.loads(event.pop("payload_json"))
            events.append(event)
        return events

    def children(self, run_id: str) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM runs WHERE parent_run_id = ? ORDER BY started_at",
                (run_id,),
            ).fetchall()
        return [dict(row) for row in rows]
