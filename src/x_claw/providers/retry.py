from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import Any

from ..core.models import Message, ModelResponse, ModelStreamEvent
from ..core.protocols import LLMProvider
from .errors import ProviderError


class RetryingProvider:
    def __init__(
        self,
        provider: LLMProvider,
        *,
        max_retries: int = 2,
        base_delay_seconds: float = 0.5,
        max_delay_seconds: float = 4.0,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries 不能小于 0")
        if base_delay_seconds < 0 or max_delay_seconds < 0:
            raise ValueError("重试等待时间不能小于 0")
        self.provider = provider
        self.name = provider.name
        self.model = provider.model
        self.max_retries = max_retries
        self.base_delay_seconds = base_delay_seconds
        self.max_delay_seconds = max_delay_seconds

    async def generate(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> ModelResponse:
        attempts = 0
        while True:
            attempts += 1
            try:
                response = await self.provider.generate(messages, tools)
            except ProviderError as exc:
                exc.attempts = attempts
                if not exc.retryable or attempts > self.max_retries:
                    raise
                delay = min(
                    self.max_delay_seconds,
                    self.base_delay_seconds * (2 ** (attempts - 1)),
                )
                if delay:
                    await asyncio.sleep(delay)
                continue
            response.attempts = attempts
            response.retry_count = attempts - 1
            return response

    async def stream(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> AsyncIterator[ModelStreamEvent]:
        attempts = 0
        while True:
            attempts += 1
            emitted = False
            try:
                if hasattr(self.provider, "stream"):
                    iterator = self.provider.stream(messages, tools)
                else:
                    response = await self.provider.generate(messages, tools)

                    async def fallback():
                        yield ModelStreamEvent(delta=response.message.content or "")
                        yield ModelStreamEvent(response=response)

                    iterator = fallback()
                async for event in iterator:
                    if event.delta:
                        emitted = True
                    if event.response is not None:
                        event.response.attempts = attempts
                        event.response.retry_count = attempts - 1
                    yield event
                return
            except ProviderError as exc:
                exc.attempts = attempts
                if emitted or not exc.retryable or attempts > self.max_retries:
                    raise
                delay = min(
                    self.max_delay_seconds,
                    self.base_delay_seconds * (2 ** (attempts - 1)),
                )
                if delay:
                    await asyncio.sleep(delay)
