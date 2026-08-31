"""Small in-process inbox for followups, steering and explained cancellation."""

from __future__ import annotations

from collections import defaultdict, deque
from threading import RLock

from .request_tasks import RequestTaskService


class AgentInbox:
    def __init__(self, request_tasks: RequestTaskService) -> None:
        self.request_tasks = request_tasks
        self._followups: dict[str, deque[str]] = defaultdict(deque)
        self._steers: dict[str, deque[str]] = defaultdict(deque)
        self._cancel_reasons: dict[str, str] = {}
        self._lock = RLock()

    def followup(self, session_id: str, message: str) -> None:
        self._enqueue(self._followups, session_id, message)

    def steer(self, session_id: str, message: str) -> None:
        self._enqueue(self._steers, session_id, message)

    def consume_followups(self, session_id: str) -> tuple[str, ...]:
        return self._consume(self._followups, session_id)

    def consume_steers(self, session_id: str) -> tuple[str, ...]:
        return self._consume(self._steers, session_id)

    def cancel(self, request_id: str, reason: str) -> bool:
        reason = self._validate_message(reason)
        cancelled = self.request_tasks.cancel(request_id)
        if cancelled:
            with self._lock:
                self._cancel_reasons[request_id] = reason
        return cancelled

    def cancel_reason(self, request_id: str) -> str | None:
        with self._lock:
            return self._cancel_reasons.get(request_id)

    def consume_cancel_reason(self, request_id: str) -> str | None:
        with self._lock:
            return self._cancel_reasons.pop(request_id, None)

    def _enqueue(
        self,
        queue: dict[str, deque[str]],
        session_id: str,
        message: str,
    ) -> None:
        if not session_id.strip():
            raise ValueError("session_id 不能为空")
        message = self._validate_message(message)
        with self._lock:
            queue[session_id].append(message)

    def _consume(
        self,
        queue: dict[str, deque[str]],
        session_id: str,
    ) -> tuple[str, ...]:
        with self._lock:
            messages = tuple(queue.pop(session_id, ()))
        return messages

    @staticmethod
    def _validate_message(message: str) -> str:
        message = message.strip()
        if not message:
            raise ValueError("消息不能为空")
        return message
