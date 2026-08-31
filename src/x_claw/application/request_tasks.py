"""Explicit registry for cancellable Web request tasks."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from contextlib import asynccontextmanager
from typing import Any


class RequestTaskService:
    def __init__(self) -> None:
        self.tasks: dict[str, asyncio.Task] = {}
        self._session_locks: dict[str, asyncio.Lock] = {}

    def create(self, request_id: str, awaitable: Awaitable[Any]) -> asyncio.Task:
        if self.contains(request_id):
            close = getattr(awaitable, "close", None)
            if close is not None:
                close()
            raise ValueError(f"Request ID 已在运行: {request_id}")
        task = asyncio.create_task(awaitable, name=f"http-request:{request_id}")
        self.tasks[request_id] = task
        task.add_done_callback(
            lambda completed: (
                self.tasks.pop(request_id, None)
                if self.tasks.get(request_id) is completed
                else None
            )
        )
        return task

    def cancel(self, request_id: str) -> bool:
        task = self.tasks.get(request_id)
        if task is None or task.done():
            return False
        task.cancel()
        return True

    def contains(self, request_id: str) -> bool:
        task = self.tasks.get(request_id)
        return task is not None and not task.done()

    @asynccontextmanager
    async def session_turn(self, session_id: str):
        lock = self._session_locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            yield
