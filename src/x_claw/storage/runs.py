from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from .database import Database
from .time import beijing_now, utc_now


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
        request_id: str | None = None,
    ) -> str:
        run_id = uuid.uuid4().hex
        root_run_id = root_run_id or run_id
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO runs(
                    id, session_id, provider, model, status, phase, started_at,
                    parent_run_id, root_run_id, task_id, agent_name, request_id
                ) VALUES (?, ?, ?, ?, 'running', 'running', ?, ?, ?, ?, ?, ?)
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
                    request_id,
                ),
            )
        return run_id

    def finish(self, run_id: str, *, status: str, error: str | None = None) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """
                UPDATE runs
                SET status = ?, phase = ?, error = ?, ended_at = ?
                WHERE id = ?
                """,
                (status, status, error, utc_now(), run_id),
            )

    def finish_if_running(
        self,
        run_id: str,
        *,
        status: str,
        error: str | None = None,
    ) -> bool:
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE runs
                SET status = ?, phase = ?, error = ?, ended_at = ?
                WHERE id = ? AND status = 'running'
                """,
                (status, status, error, utc_now(), run_id),
            )
        return cursor.rowcount > 0

    def recover_interrupted(self) -> list[str]:
        ended_at = utc_now()
        event_time = beijing_now().isoformat(timespec="milliseconds")
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT id, session_id FROM runs WHERE status = 'running' ORDER BY started_at"
            ).fetchall()
            if not rows:
                return []
            run_ids = [str(row["id"]) for row in rows]
            connection.executemany(
                """
                UPDATE runs
                SET status = 'interrupted', phase = 'interrupted',
                    error = 'process_restarted', ended_at = ?
                WHERE id = ? AND status = 'running'
                """,
                [(ended_at, run_id) for run_id in run_ids],
            )
            connection.executemany(
                """
                INSERT INTO run_events(
                    run_id, session_id, step, event_type, payload_json, created_at
                ) VALUES (?, ?, NULL, 'run.interrupted', ?, ?)
                """,
                [
                    (
                        row["id"],
                        row["session_id"],
                        json.dumps(
                            {"reason": "process_restarted"},
                            ensure_ascii=False,
                        ),
                        event_time,
                    )
                    for row in rows
                ],
            )
        return run_ids

    def set_phase(self, run_id: str, phase: str) -> None:
        with self.database.connect() as connection:
            connection.execute(
                "UPDATE runs SET phase = ? WHERE id = ? AND status = 'running'",
                (phase, run_id),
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

    def list(
        self,
        *,
        limit: int = 20,
        status: str | None = None,
        agent_name: str | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 200))
        clauses = []
        values: list[Any] = []
        if status:
            clauses.append("status = ?")
            values.append(status)
        if agent_name:
            clauses.append("agent_name = ?")
            values.append(agent_name)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        values.append(limit)
        with self.database.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM runs
                {where}
                ORDER BY started_at DESC
                LIMIT ?
                """,
                values,
            ).fetchall()
        return [dict(row) for row in rows]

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

    def events_for_request(
        self,
        request_id: str,
        *,
        after_id: int = 0,
    ) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT run_events.*
                FROM run_events
                JOIN runs ON runs.id = run_events.run_id
                WHERE runs.request_id = ? AND run_events.id > ?
                ORDER BY run_events.id
                """,
                (request_id, max(0, after_id)),
            ).fetchall()
        events = []
        for row in rows:
            event = dict(row)
            event["payload"] = json.loads(event.pop("payload_json"))
            events.append(event)
        return events

    def events_for_session(
        self,
        session_id: str,
        *,
        after_id: int = 0,
    ) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM run_events
                WHERE session_id = ? AND id > ?
                ORDER BY id
                """,
                (session_id, max(0, after_id)),
            ).fetchall()
        events = []
        for row in rows:
            event = dict(row)
            event["payload"] = json.loads(event.pop("payload_json"))
            events.append(event)
        return events

    def runs_for_request(self, request_id: str) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM runs WHERE request_id = ? ORDER BY started_at",
                (request_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def children(self, run_id: str) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM runs WHERE parent_run_id = ? ORDER BY started_at",
                (run_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def for_task(self, task_id: str) -> dict[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM runs WHERE task_id = ? ORDER BY started_at DESC LIMIT 1",
                (task_id,),
            ).fetchone()
        return dict(row) if row else None

    def metrics(self, run_id: str, *, include_children: bool = False) -> dict[str, Any]:
        run_ids = [run_id]
        if include_children:
            run_ids.extend(item["id"] for item in self.children(run_id))
        events = [
            event
            for current_run_id in run_ids
            for event in self.events(current_run_id)
        ]
        model_events = [
            event
            for event in events
            if event["event_type"]
            in {
                "model.responded",
                "agent.planning.model.responded",
                "agent.synthesis.model.responded",
            }
        ]
        tool_events = [
            event for event in events if event["event_type"] == "tool.completed"
        ]
        worker_events = [
            event
            for event in events
            if event["event_type"] in {"agent.task.completed", "agent.task.failed"}
        ]
        failed_model_events = [
            event
            for event in events
            if event["event_type"]
            in {
                "model.failed",
                "agent.planning.model.failed",
                "agent.synthesis.failed",
            }
        ]
        stream_events = [
            event
            for event in events
            if event["event_type"]
            in {"model.stream.completed", "agent.synthesis.stream.completed"}
        ]
        first_token_values = [
            float(event["payload"]["time_to_first_token_ms"])
            for event in stream_events
            if event["payload"].get("time_to_first_token_ms") is not None
        ]
        latest_budget_events = []
        for current_run_id in run_ids:
            current = [
                event
                for event in self.events(current_run_id)
                if event["event_type"] == "budget.usage"
            ]
            if current:
                latest_budget_events.append(current[-1])
        aggregate_budget_events = [
            event
            for event in self.events(run_id)
            if event["event_type"]
            in {"multi_agent.budget.usage", "multi_agent.budget.exceeded"}
        ]
        aggregate_budget = (
            aggregate_budget_events[-1]["payload"]
            if aggregate_budget_events
            else None
        )
        run = self.get(run_id)
        return {
            "run_count": len(run_ids),
            "model_requests": len(model_events) + len(failed_model_events),
            "model_successes": len(model_events),
            "model_failures": len(failed_model_events),
            "model_attempts": sum(
                int(event["payload"].get("attempts", 1)) for event in model_events
            )
            + sum(
                int(event["payload"].get("attempts", 1))
                for event in failed_model_events
            ),
            "input_tokens": sum(
                int(event["payload"].get("input_tokens", 0)) for event in model_events
            ),
            "output_tokens": sum(
                int(event["payload"].get("output_tokens", 0)) for event in model_events
            ),
            "retry_count": sum(
                int(event["payload"].get("retry_count", 0)) for event in model_events
            )
            + sum(
                int(event["payload"].get("retry_count", 0))
                for event in failed_model_events
            ),
            "model_duration_ms": round(
                sum(float(event["payload"].get("duration_ms", 0)) for event in model_events),
                3,
            ),
            "model_queue_wait_ms": round(
                sum(
                    float(event["payload"].get("queue_wait_ms", 0))
                    for event in model_events
                ),
                3,
            ),
            "stream_requests": len(stream_events),
            "stream_chunks": sum(
                int(event["payload"].get("chunk_count", 0))
                for event in stream_events
            ),
            "stream_output_chars": sum(
                int(event["payload"].get("output_chars", 0))
                for event in stream_events
            ),
            "time_to_first_token_ms": (
                round(sum(first_token_values) / len(first_token_values), 3)
                if first_token_values
                else None
            ),
            "stream_duration_ms": round(
                sum(
                    float(event["payload"].get("stream_duration_ms", 0))
                    for event in stream_events
                ),
                3,
            ),
            "estimated_cost_usd": round(
                (
                    float(aggregate_budget.get("estimated_cost_usd", 0))
                    if aggregate_budget is not None
                    else sum(
                        float(event["payload"].get("estimated_cost_usd", 0))
                        for event in latest_budget_events
                    )
                ),
                8,
            ),
            "budget_exceeded": sum(
                event["event_type"]
                in {"budget.exceeded", "multi_agent.budget.exceeded"}
                for event in events
            ),
            "aggregate_budget": aggregate_budget,
            "tool_calls": len(tool_events),
            "tool_duration_ms": round(
                sum(float(event["payload"].get("duration_ms", 0)) for event in tool_events),
                3,
            ),
            "worker_tasks": len(worker_events),
            "worker_duration_ms": round(
                sum(float(event["payload"].get("duration_ms", 0)) for event in worker_events),
                3,
            ),
            "wall_duration_ms": _run_duration_ms(run) if run else None,
        }


def _run_duration_ms(run: dict[str, Any]) -> float:
    started_at = datetime.fromisoformat(run["started_at"])
    ended_at = (
        datetime.fromisoformat(run["ended_at"])
        if run.get("ended_at")
        else beijing_now()
    )
    return round((ended_at - started_at).total_seconds() * 1000, 3)
