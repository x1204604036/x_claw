from __future__ import annotations

import json
from typing import Any

from ..agents.tasks import AgentTask, AgentTaskResult
from .database import Database
from .time import utc_now


class AgentTaskStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    def create(self, task: AgentTask, root_run_id: str, parent_run_id: str) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO agent_tasks(
                    id, root_run_id, parent_run_id, assigned_agent, objective,
                    expected_output, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    task.id,
                    root_run_id,
                    parent_run_id,
                    task.assigned_agent,
                    task.objective,
                    task.expected_output,
                    utc_now(),
                ),
            )

    def recover_interrupted(self) -> int:
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE agent_tasks
                SET status = 'cancelled', error = 'process_restarted', ended_at = ?
                WHERE status IN ('pending', 'running')
                """,
                (utc_now(),),
            )
        return cursor.rowcount

    def start(self, task_id: str) -> None:
        with self.database.connect() as connection:
            connection.execute(
                "UPDATE agent_tasks SET status = 'running', started_at = ? WHERE id = ?",
                (utc_now(), task_id),
            )

    def finish(self, result: AgentTaskResult) -> None:
        payload = {
            "summary": result.summary,
            "evidence": result.evidence,
            "artifacts": result.artifacts,
        }
        with self.database.connect() as connection:
            connection.execute(
                """
                UPDATE agent_tasks
                SET status = ?, child_run_id = ?, result_json = ?, error = ?, ended_at = ?
                WHERE id = ?
                """,
                (
                    result.status,
                    result.child_run_id,
                    json.dumps(payload, ensure_ascii=False),
                    result.error,
                    utc_now(),
                    result.task_id,
                ),
            )

    def list_for_root(self, root_run_id: str) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM agent_tasks WHERE root_run_id = ? ORDER BY created_at",
                (root_run_id,),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["result"] = json.loads(item.pop("result_json")) if item["result_json"] else None
            result.append(item)
        return result
