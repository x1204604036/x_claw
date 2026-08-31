"""Tool-call batch execution shared by the Agent loop."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass

from ..agents.hooks import (
    AgentLoopHooks,
    ToolCallHookContext,
    ToolResultHookContext,
    TurnEndHookContext,
)
from ..tools.executor import ToolExecutor
from .budget import BudgetExceeded, BudgetTracker
from .events import AgentEvent, EventType, RuntimeObserver, emit_agent_event
from .models import Message, ToolCall


@dataclass(frozen=True, slots=True)
class ToolDispatchRequest:
    tool_calls: tuple[ToolCall, ...]
    observer: RuntimeObserver
    budget: BudgetTracker
    step: int
    step_started_at: float
    turn_started_at: float


class ToolCallDispatcher:
    """Execute one ordered ToolCall batch and produce Tool messages."""

    def __init__(
        self,
        executor: ToolExecutor,
        *,
        hooks: AgentLoopHooks | None = None,
        aggregate_budget: BudgetTracker | None = None,
        aggregate_observer: RuntimeObserver | None = None,
        aggregate_context: dict[str, object] | None = None,
    ) -> None:
        self.executor = executor
        self.hooks = hooks or AgentLoopHooks()
        self.aggregate_budget = aggregate_budget
        self.aggregate_observer = aggregate_observer
        self.aggregate_context = aggregate_context or {}

    async def dispatch(self, request: ToolDispatchRequest) -> tuple[Message, ...]:
        names = ", ".join(call.name for call in request.tool_calls)
        request.observer.emit(
            "reasoning.summary",
            {"phase": "tool_selection", "summary": f"模型选择调用工具：{names}。"},
            step=request.step,
        )
        messages = []
        for call in request.tool_calls:
            messages.append(await self._execute_one(call, request))
        _emit_step_ended(
            request.observer,
            request.step,
            request.step_started_at,
            status="continued",
            tool_call_count=len(request.tool_calls),
        )
        return tuple(messages)

    async def _execute_one(
        self,
        call: ToolCall,
        request: ToolDispatchRequest,
    ) -> Message:
        await self.hooks.before_tool_call(ToolCallHookContext(request.step, call))
        try:
            request.budget.before_tool()
            self._aggregate_before_tool()
        except BudgetExceeded as exc:
            await self._end_for_budget(request, exc)
            raise
        emit_agent_event(
            request.observer,
            AgentEvent.create(
                EventType.TOOL_STARTED,
                {
                    "tool_call_id": call.id,
                    "name": call.name,
                    "arguments": call.arguments,
                },
                step=request.step,
            ),
        )
        started_at = time.monotonic()
        try:
            outcome = await self.executor.execute_outcome(
                call,
                request.observer,
                step=request.step,
            )
            payload = {"ok": True, "result": outcome.model_content}
            await self.hooks.after_tool_call(
                ToolResultHookContext(
                    request.step,
                    call,
                    True,
                    result=outcome.model_content,
                )
            )
            emit_agent_event(
                request.observer,
                AgentEvent.create(
                    EventType.TOOL_COMPLETED,
                    {
                        "tool_call_id": call.id,
                        "name": call.name,
                        "result": outcome.display_data,
                        "model_content": outcome.model_content,
                        "duration_ms": outcome.duration_ms,
                    },
                    step=request.step,
                ),
            )
            request.observer.emit(
                "reasoning.summary",
                {
                    "phase": "tool_result",
                    "summary": (
                        f"工具 {call.name} 已完成，结果会加入上下文，"
                        "供模型生成下一步答复。"
                    ),
                },
                step=request.step,
            )
        except asyncio.CancelledError:
            await self._end_for_cancellation(call, request, started_at)
            raise
        except Exception as exc:
            payload = {
                "ok": False,
                "error": type(exc).__name__,
                "message": str(exc),
            }
            await self.hooks.after_tool_call(
                ToolResultHookContext(request.step, call, False, error=exc)
            )
            emit_agent_event(
                request.observer,
                AgentEvent.create(
                    EventType.TOOL_FAILED,
                    {
                        "tool_call_id": call.id,
                        "name": call.name,
                        "error": type(exc).__name__,
                        "message": str(exc),
                        "duration_ms": _elapsed_ms(started_at),
                    },
                    step=request.step,
                ),
            )
        message = Message(
            role="tool",
            content=json.dumps(payload, ensure_ascii=False, default=str),
            tool_call_id=call.id,
            name=call.name,
        )
        request.observer.record_message(message, step=request.step)
        return message

    async def _end_for_budget(
        self,
        request: ToolDispatchRequest,
        error: BudgetExceeded,
    ) -> None:
        await self.hooks.before_turn_end(
            TurnEndHookContext("failed", request.step, error=error)
        )
        _emit_step_ended(
            request.observer,
            request.step,
            request.step_started_at,
            status="failed",
            error=type(error).__name__,
        )
        _emit_turn_ended(
            request.observer,
            request.turn_started_at,
            status="failed",
            steps=request.step,
            error=type(error).__name__,
        )
        request.observer.emit(
            "budget.exceeded",
            {
                "dimension": error.dimension,
                "limit": error.limit,
                "actual": error.actual,
                **request.budget.snapshot(),
            },
            step=request.step,
        )

    async def _end_for_cancellation(
        self,
        call: ToolCall,
        request: ToolDispatchRequest,
        started_at: float,
    ) -> None:
        error = asyncio.CancelledError()
        await self.hooks.after_tool_call(
            ToolResultHookContext(request.step, call, False, error=error)
        )
        await self.hooks.before_turn_end(
            TurnEndHookContext("cancelled", request.step, error=error)
        )
        emit_agent_event(
            request.observer,
            AgentEvent.create(
                EventType.TOOL_CANCELLED,
                {
                    "tool_call_id": call.id,
                    "name": call.name,
                    "cancelled_at": "tool_execution",
                    "duration_ms": _elapsed_ms(started_at),
                },
                step=request.step,
            ),
        )
        _emit_step_ended(
            request.observer,
            request.step,
            request.step_started_at,
            status="cancelled",
            error="CancelledError",
        )
        _emit_turn_ended(
            request.observer,
            request.turn_started_at,
            status="cancelled",
            steps=request.step,
            error="CancelledError",
        )

    def _aggregate_before_tool(self) -> None:
        if self.aggregate_budget is None:
            return
        try:
            self.aggregate_budget.before_tool()
        except BudgetExceeded as exc:
            if self.aggregate_observer is not None:
                self.aggregate_observer.emit(
                    "multi_agent.budget.exceeded",
                    {
                        **self.aggregate_context,
                        "dimension": exc.dimension,
                        "limit": exc.limit,
                        "actual": exc.actual,
                        **self.aggregate_budget.snapshot(),
                    },
                )
            raise
        if self.aggregate_observer is not None:
            self.aggregate_observer.emit(
                "multi_agent.budget.usage",
                {**self.aggregate_context, **self.aggregate_budget.snapshot()},
            )


def _elapsed_ms(started_at: float) -> float:
    return round((time.monotonic() - started_at) * 1000, 3)


def _emit_step_ended(
    observer: RuntimeObserver,
    step: int,
    started_at: float,
    *,
    status: str,
    tool_call_count: int = 0,
    error: str | None = None,
) -> None:
    emit_agent_event(
        observer,
        AgentEvent.create(
            EventType.STEP_ENDED,
            {
                "status": status,
                "tool_call_count": tool_call_count,
                "duration_ms": _elapsed_ms(started_at),
                "error": error,
            },
            step=step,
        ),
    )


def _emit_turn_ended(
    observer: RuntimeObserver,
    started_at: float,
    *,
    status: str,
    steps: int,
    error: str | None = None,
) -> None:
    emit_agent_event(
        observer,
        AgentEvent.create(
            EventType.TURN_ENDED,
            {
                "status": status,
                "steps": steps,
                "duration_ms": _elapsed_ms(started_at),
                "error": error,
            },
        ),
    )


__all__ = ["ToolCallDispatcher", "ToolDispatchRequest"]
