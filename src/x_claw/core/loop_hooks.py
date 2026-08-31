from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import Message, ToolCall


@dataclass(frozen=True, slots=True)
class StepHookContext:
    step: int
    messages: tuple[Message, ...]
    tool_schemas: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class ModelRequestHookContext:
    step: int
    provider: str
    model: str
    messages: tuple[Message, ...]
    tool_schemas: tuple[dict[str, Any], ...]
    model_call_id: str | None


@dataclass(frozen=True, slots=True)
class ModelErrorHookContext:
    step: int
    provider: str
    model: str
    error: BaseException


@dataclass(frozen=True, slots=True)
class ToolCallHookContext:
    step: int
    tool_call: ToolCall


@dataclass(frozen=True, slots=True)
class ToolResultHookContext:
    step: int
    tool_call: ToolCall
    success: bool
    result: Any = None
    error: BaseException | None = None


@dataclass(frozen=True, slots=True)
class TurnEndHookContext:
    status: str
    steps: int
    answer: str | None = None
    error: BaseException | None = None


class AgentLoopHooks:
    """Optional extension points around the explicit Agent loop."""

    async def before_step(self, context: StepHookContext) -> None:
        return None

    async def before_model_request(self, context: ModelRequestHookContext) -> None:
        return None

    async def on_model_error(self, context: ModelErrorHookContext) -> None:
        return None

    async def before_tool_call(self, context: ToolCallHookContext) -> None:
        return None

    async def after_tool_call(self, context: ToolResultHookContext) -> None:
        return None

    async def before_turn_end(self, context: TurnEndHookContext) -> None:
        return None


__all__ = [
    "AgentLoopHooks",
    "ModelErrorHookContext",
    "ModelRequestHookContext",
    "StepHookContext",
    "ToolCallHookContext",
    "ToolResultHookContext",
    "TurnEndHookContext",
]
