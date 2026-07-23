from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

from ..core.models import Message, ModelResponse, ModelStreamEvent
from ..core.protocols import LLMProvider


class ConcurrencyLimitedProvider:
    def __init__(
        self,
        provider: LLMProvider,
        semaphore: asyncio.Semaphore,
    ) -> None:
        self.provider = provider
        self.semaphore = semaphore
        self.name = provider.name
        self.model = provider.model

    async def generate(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> ModelResponse:
        queued_at = time.monotonic()
        async with self.semaphore:
            queue_wait_ms = round((time.monotonic() - queued_at) * 1000, 3)
            response = await self.provider.generate(messages, tools)
        response.queue_wait_ms = queue_wait_ms
        return response

    async def stream(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> AsyncIterator[ModelStreamEvent]:
        queued_at = time.monotonic()
        async with self.semaphore:
            queue_wait_ms = round((time.monotonic() - queued_at) * 1000, 3)
            if not hasattr(self.provider, "stream"):
                response = await self.provider.generate(messages, tools)
                response.queue_wait_ms = queue_wait_ms
                yield ModelStreamEvent(delta=response.message.content or "")
                yield ModelStreamEvent(response=response)
                return
            async for event in self.provider.stream(messages, tools):
                if event.response is not None:
                    event.response.queue_wait_ms = queue_wait_ms
                yield event
