from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from .database import Database
from .time import utc_now


class ApprovalNotPending(RuntimeError):
    pass


class ApprovalStore:
    def __init__(self, database: Database) -> None:
        self.database = database
        self._waiters: dict[str, asyncio.Future[bool]] = {}
        with self.database.connect() as connection:
            connection.execute(
                """
                UPDATE tool_approvals
                SET status = 'expired', decided_at = ?
                WHERE status = 'pending' AND expires_at <= ?
                """,
                (utc_now(), utc_now()),
            )

    def create(
        self,
        *,
        request_id: str | None,
        session_id: str,
        run_id: str,
        tool_call_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        timeout_seconds: float,
    ) -> dict[str, Any]:
        approval_id = uuid.uuid4().hex
        expires_at = (
            datetime.now(timezone.utc) + timedelta(seconds=timeout_seconds)
        ).isoformat()
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO tool_approvals(
                    id, request_id, session_id, run_id, tool_call_id,
                    tool_name, arguments_json, status, requested_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    approval_id,
                    request_id,
                    session_id,
                    run_id,
                    tool_call_id,
                    tool_name,
                    json.dumps(arguments, ensure_ascii=False, default=str),
                    utc_now(),
                    expires_at,
                ),
            )
        self._waiters[approval_id] = asyncio.get_running_loop().create_future()
        result = self.get(approval_id)
        if result is None:
            raise KeyError(approval_id)
        return result

    async def wait(self, approval_id: str, timeout_seconds: float) -> bool:
        waiter = self._waiters[approval_id]
        try:
            return await asyncio.wait_for(
                asyncio.shield(waiter),
                timeout=timeout_seconds,
            )
        except TimeoutError:
            try:
                self._finish(approval_id, "expired", approved=False)
                return False
            except ApprovalNotPending:
                current = self.get(approval_id)
                return bool(current and current["status"] == "approved")
        except asyncio.CancelledError:
            try:
                self._finish(approval_id, "cancelled", approved=False)
            except ApprovalNotPending:
                pass
            raise
        finally:
            self._waiters.pop(approval_id, None)

    def approve(self, approval_id: str) -> dict[str, Any]:
        return self._finish(approval_id, "approved", approved=True)

    def reject(self, approval_id: str) -> dict[str, Any]:
        return self._finish(approval_id, "rejected", approved=False)

    def _finish(
        self,
        approval_id: str,
        status: str,
        *,
        approved: bool,
    ) -> dict[str, Any]:
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE tool_approvals
                SET status = ?, decided_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (status, utc_now(), approval_id),
            )
        if cursor.rowcount == 0:
            current = self.get(approval_id)
            if current is None:
                raise KeyError(approval_id)
            if current["status"] != status:
                raise ApprovalNotPending(
                    f"审批已结束，当前状态: {current['status']}"
                )
        waiter = self._waiters.get(approval_id)
        if waiter is not None and not waiter.done():
            waiter.set_result(approved)
        result = self.get(approval_id)
        if result is None:
            raise KeyError(approval_id)
        return result

    def get(self, approval_id: str) -> dict[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM tool_approvals WHERE id = ?",
                (approval_id,),
            ).fetchone()
        return _approval_row(row) if row else None

    def list(
        self,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 200))
        with self.database.connect() as connection:
            if status:
                rows = connection.execute(
                    """
                    SELECT * FROM tool_approvals
                    WHERE status = ?
                    ORDER BY requested_at DESC
                    LIMIT ?
                    """,
                    (status, limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT * FROM tool_approvals
                    ORDER BY requested_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [_approval_row(row) for row in rows]


def _approval_row(row) -> dict[str, Any]:
    item = dict(row)
    item["arguments"] = json.loads(item.pop("arguments_json"))
    return item
