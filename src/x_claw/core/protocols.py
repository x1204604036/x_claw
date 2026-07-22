from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, Sequence

from .models import Message, ModelResponse
if TYPE_CHECKING:
    from ..tools.context import ToolContext


class LLMProvider(Protocol):
    name: str
    model: str

    async def generate(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> ModelResponse: ...


class Tool(Protocol):
    name: str
    description: str
    input_schema: dict[str, Any]

    async def execute(self, arguments: dict[str, Any], context: "ToolContext") -> Any: ...
