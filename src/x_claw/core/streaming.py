from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from .models import Message, ModelResponse
from .protocols import LLMProvider

StreamHandler = Callable[[str], Awaitable[None]]


async def generate_with_stream(
    provider: LLMProvider,
    messages: Sequence[Message],
    tools: Sequence[dict[str, Any]],
    handler: StreamHandler | None = None,
) -> ModelResponse:
    """Use native provider streaming when a consumer is present."""
    if handler is None or not hasattr(provider, "stream"):
        return await provider.generate(messages, tools)

    response: ModelResponse | None = None
    async for event in provider.stream(messages, tools):
        if event.delta:
            await handler(event.delta)
        if event.response is not None:
            response = event.response
    if response is None:
        raise RuntimeError("模型流在结束前没有返回完整响应")
    return response
