from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from typing import Any

from ..core.models import Message, ModelResponse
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
