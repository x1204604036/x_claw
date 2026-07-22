from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence
from typing import Any

from ..core.models import Message, ModelResponse


class FakeProvider:
    name = "fake"
    model = "scripted-fake"

    def __init__(self, responses: Iterable[ModelResponse]) -> None:
        self._responses = deque(responses)
        self.requests: list[list[Message]] = []
        self.tool_requests: list[list[dict[str, Any]]] = []

    async def generate(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> ModelResponse:
        self.requests.append(list(messages))
        self.tool_requests.append(list(tools))
        if not self._responses:
            raise RuntimeError("FakeProvider 没有剩余的脚本响应")
        return self._responses.popleft()
