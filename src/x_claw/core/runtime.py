from __future__ import annotations

import asyncio
import json
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

from .budget import BudgetExceeded, BudgetLimits, BudgetTracker
from .events import NullObserver, RuntimeObserver
from .models import Message
from .protocols import LLMProvider
from .streaming import StreamHandler, generate_with_stream
from ..tools.context import ToolContext
from ..tools.executor import ToolExecutor
from ..tools.policy import ToolPolicy
from ..tools.registry import ToolRegistry


class StepLimitExceeded(RuntimeError):
    pass


class AgentRuntime:
    def __init__(
        self,
        provider: LLMProvider,
        tools: ToolRegistry,
        *,
        max_steps: int = 10,
        tool_timeout: float = 30.0,
        tool_executor: ToolExecutor | None = None,
        budget_limits: BudgetLimits | None = None,
        aggregate_budget: BudgetTracker | None = None,
        aggregate_observer: RuntimeObserver | None = None,
        aggregate_context: dict[str, object] | None = None,
        aggregate_input_cost_per_million: float = 0.0,
        aggregate_output_cost_per_million: float = 0.0,
    ) -> None:
        if max_steps < 1:
            raise ValueError("max_steps 必须大于 0")
        self.provider = provider
        self.tools = tools
        self.max_steps = max_steps
        self.tool_timeout = tool_timeout
        self.budget_limits = budget_limits or BudgetLimits(
            max_model_requests=max_steps
        )
        self.aggregate_budget = aggregate_budget
        self.aggregate_observer = aggregate_observer
        self.aggregate_context = aggregate_context or {}
        self.aggregate_input_cost_per_million = aggregate_input_cost_per_million
        self.aggregate_output_cost_per_million = aggregate_output_cost_per_million
        self.tool_executor = tool_executor or ToolExecutor(
            tools,
            ToolPolicy({name: "allow" for name in tools.names()}),
            ToolContext(
                session_id="",
                run_id="",
                workspace=Path.cwd(),
                artifact_dir=Path(tempfile.gettempdir()) / "x_claw-artifacts",
                timeout_seconds=tool_timeout,
            ),
        )

    async def run(
        self,
        user_input: str,
        history: Sequence[Message] | None = None,
        *,
        system_prompt: str = "你是一个可靠的个人 AI 助手。",
        observer: RuntimeObserver | None = None,
        stream_handler: StreamHandler | None = None,
    ) -> tuple[str, list[Message]]:
        observer = observer or NullObserver()
        started_at = time.monotonic()
        messages = list(history or [])
        if not messages or messages[0].role != "system":
            messages.insert(0, Message(role="system", content=system_prompt))
        user_message = Message(role="user", content=user_input)
        messages.append(user_message)
        observer.emit("query.received", {"query": user_input})
        observer.record_message(user_message)
        budget = BudgetTracker(self.budget_limits)
        observer.emit(
            "budget.prepared",
            {
                "max_duration_seconds": self.budget_limits.max_duration_seconds,
                "max_model_requests": self.budget_limits.max_model_requests,
                "max_tool_calls": self.budget_limits.max_tool_calls,
                "max_total_tokens": self.budget_limits.max_total_tokens,
                "max_estimated_cost_usd": self.budget_limits.max_estimated_cost_usd,
            },
        )

        for step in range(1, self.max_steps + 1):
            tool_schemas = self.tools.schemas(self.tool_executor.available_tools)
            observer.emit(
                "context.prepared",
                {"message_count": len(messages), "tool_count": len(tool_schemas)},
                step=step,
            )
            observer.emit(
                "model.requested",
                {"provider": self.provider.name, "model": self.provider.model},
                step=step,
            )
            model_started_at = time.monotonic()
            chunk_count = 0
            streamed_chars = 0
            streamed_parts: list[str] = []
            first_chunk_at: float | None = None
            model_invoked = False
            model_call_recorded = False

            async def handle_delta(delta: str) -> None:
                nonlocal chunk_count, streamed_chars, first_chunk_at
                if first_chunk_at is None:
                    first_chunk_at = time.monotonic()
                chunk_count += 1
                streamed_chars += len(delta)
                streamed_parts.append(delta)
                observer.emit(
                    "model.stream.delta",
                    {
                        "content": delta,
                        "chunk_index": chunk_count,
                        "output_chars": streamed_chars,
                    },
                    step=step,
                )
                if stream_handler is not None:
                    await stream_handler(delta)

            try:
                budget.before_model()
                self._aggregate_before_model()
                if stream_handler is not None:
                    observer.emit(
                        "model.stream.started",
                        {"provider": self.provider.name, "model": self.provider.model},
                        step=step,
                    )
                model_invoked = True
                response = await generate_with_stream(
                    self.provider,
                    messages,
                    tool_schemas,
                    handle_delta if stream_handler is not None else None,
                )
                _record_model_call(
                    observer,
                    messages,
                    tool_schemas,
                    status="completed",
                    step=step,
                    response=response,
                    duration_ms=_elapsed_ms(model_started_at),
                    time_to_first_token_ms=_first_token_ms(
                        model_started_at,
                        first_chunk_at,
                    ),
                    chunk_count=chunk_count,
                )
                model_call_recorded = True
                self._aggregate_after_model(response.usage)
                budget.after_model(response.usage)
                observer.emit("budget.usage", budget.snapshot(), step=step)
            except BudgetExceeded as exc:
                observer.emit(
                    "budget.exceeded",
                    {
                        "dimension": exc.dimension,
                        "limit": exc.limit,
                        "actual": exc.actual,
                        **budget.snapshot(),
                    },
                    step=step,
                )
                raise
            except asyncio.CancelledError:
                if model_invoked and not model_call_recorded:
                    _record_model_call(
                        observer,
                        messages,
                        tool_schemas,
                        status="cancelled",
                        step=step,
                        error={"error": "CancelledError", "message": "模型调用已取消"},
                        duration_ms=_elapsed_ms(model_started_at),
                        time_to_first_token_ms=_first_token_ms(
                            model_started_at,
                            first_chunk_at,
                        ),
                        chunk_count=chunk_count,
                        partial_output="".join(streamed_parts),
                    )
                if stream_handler is not None:
                    observer.emit(
                        "model.stream.cancelled",
                        {
                            "cancelled_at": "model_stream",
                            "chunk_count": chunk_count,
                            "output_chars": streamed_chars,
                            "time_to_first_token_ms": _first_token_ms(
                                model_started_at,
                                first_chunk_at,
                            ),
                            "stream_duration_ms": _elapsed_ms(model_started_at),
                        },
                        step=step,
                    )
                raise
            except Exception as exc:
                failure = {
                    "error": type(exc).__name__,
                    "message": str(exc),
                    "duration_ms": _elapsed_ms(model_started_at),
                }
                for attribute in (
                    "category",
                    "retryable",
                    "status_code",
                    "attempts",
                ):
                    value = getattr(exc, attribute, None)
                    if value is not None:
                        failure[attribute] = value
                failure["retry_count"] = max(
                    int(failure.get("attempts", 1)) - 1,
                    0,
                )
                if model_invoked and not model_call_recorded:
                    _record_model_call(
                        observer,
                        messages,
                        tool_schemas,
                        status="failed",
                        step=step,
                        error=failure,
                        duration_ms=failure["duration_ms"],
                        time_to_first_token_ms=_first_token_ms(
                            model_started_at,
                            first_chunk_at,
                        ),
                        chunk_count=chunk_count,
                        partial_output="".join(streamed_parts),
                    )
                observer.emit(
                    "model.failed",
                    failure,
                    step=step,
                )
                if stream_handler is not None:
                    observer.emit(
                        "model.stream.failed",
                        {
                            "error": type(exc).__name__,
                            "message": str(exc),
                            "chunk_count": chunk_count,
                            "output_chars": streamed_chars,
                            "time_to_first_token_ms": _first_token_ms(
                                model_started_at,
                                first_chunk_at,
                            ),
                            "stream_duration_ms": _elapsed_ms(model_started_at),
                        },
                        step=step,
                    )
                raise
            if stream_handler is not None:
                observer.emit(
                    "model.stream.completed",
                    {
                        "chunk_count": chunk_count,
                        "output_chars": streamed_chars,
                        "time_to_first_token_ms": _first_token_ms(
                            model_started_at,
                            first_chunk_at,
                        ),
                        "stream_duration_ms": _elapsed_ms(model_started_at),
                    },
                    step=step,
                )
            assistant_message = response.message
            messages.append(assistant_message)
            observer.emit(
                "model.responded",
                {
                    "content": assistant_message.content,
                    "tool_calls": [
                        {"id": call.id, "name": call.name, "arguments": call.arguments}
                        for call in assistant_message.tool_calls
                    ],
                    "input_tokens": response.usage.input_tokens,
                    "output_tokens": response.usage.output_tokens,
                    "attempts": response.attempts,
                    "retry_count": response.retry_count,
                    "queue_wait_ms": response.queue_wait_ms,
                    "finish_reason": response.finish_reason,
                    "duration_ms": _elapsed_ms(model_started_at),
                },
                step=step,
            )
            observer.record_message(assistant_message, step=step)

            if not assistant_message.tool_calls:
                observer.emit(
                    "query.completed",
                    {
                        "result": assistant_message.content or "",
                        "duration_ms": _elapsed_ms(started_at),
                    },
                    step=step,
                )
                return assistant_message.content or "", messages

            for call in assistant_message.tool_calls:
                try:
                    budget.before_tool()
                    self._aggregate_before_tool()
                except BudgetExceeded as exc:
                    observer.emit(
                        "budget.exceeded",
                        {
                            "dimension": exc.dimension,
                            "limit": exc.limit,
                            "actual": exc.actual,
                            **budget.snapshot(),
                        },
                        step=step,
                    )
                    raise
                observer.emit(
                    "tool.started",
                    {"tool_call_id": call.id, "name": call.name, "arguments": call.arguments},
                    step=step,
                )
                tool_started_at = time.monotonic()
                try:
                    result = await self.tool_executor.execute(
                        call,
                        observer,
                        step=step,
                    )
                    payload = {"ok": True, "result": result}
                    observer.emit(
                        "tool.completed",
                        {
                            "tool_call_id": call.id,
                            "name": call.name,
                            "result": result,
                            "duration_ms": _elapsed_ms(tool_started_at),
                        },
                        step=step,
                    )
                except asyncio.CancelledError:
                    observer.emit(
                        "tool.cancelled",
                        {
                            "tool_call_id": call.id,
                            "name": call.name,
                            "cancelled_at": "tool_execution",
                            "duration_ms": _elapsed_ms(tool_started_at),
                        },
                        step=step,
                    )
                    raise
                except Exception as exc:
                    payload = {
                        "ok": False,
                        "error": type(exc).__name__,
                        "message": str(exc),
                    }
                    observer.emit(
                        "tool.failed",
                        {
                            "tool_call_id": call.id,
                            "name": call.name,
                            "error": type(exc).__name__,
                            "message": str(exc),
                            "duration_ms": _elapsed_ms(tool_started_at),
                        },
                        step=step,
                    )
                tool_message = Message(
                    role="tool",
                    content=json.dumps(payload, ensure_ascii=False, default=str),
                    tool_call_id=call.id,
                    name=call.name,
                )
                messages.append(tool_message)
                observer.record_message(tool_message, step=step)

        error = StepLimitExceeded(f"Agent 超过最大执行步数: {self.max_steps}")
        observer.emit(
            "query.failed",
            {
                "error": type(error).__name__,
                "message": str(error),
                "duration_ms": _elapsed_ms(started_at),
            },
            step=self.max_steps,
        )
        raise error

    def _aggregate_before_model(self) -> None:
        if self.aggregate_budget is None:
            return
        try:
            self.aggregate_budget.before_model()
        except BudgetExceeded as exc:
            self._emit_aggregate_exceeded(exc)
            raise

    def _aggregate_after_model(self, usage) -> None:
        if self.aggregate_budget is None:
            return
        try:
            self.aggregate_budget.after_model(
                usage,
                input_cost_per_million=self.aggregate_input_cost_per_million,
                output_cost_per_million=self.aggregate_output_cost_per_million,
            )
        except BudgetExceeded as exc:
            self._emit_aggregate_exceeded(exc)
            raise
        self._emit_aggregate_usage()

    def _aggregate_before_tool(self) -> None:
        if self.aggregate_budget is None:
            return
        try:
            self.aggregate_budget.before_tool()
        except BudgetExceeded as exc:
            self._emit_aggregate_exceeded(exc)
            raise
        self._emit_aggregate_usage()

    def _emit_aggregate_usage(self) -> None:
        if self.aggregate_observer is not None and self.aggregate_budget is not None:
            self.aggregate_observer.emit(
                "multi_agent.budget.usage",
                {**self.aggregate_context, **self.aggregate_budget.snapshot()},
            )

    def _emit_aggregate_exceeded(self, exc: BudgetExceeded) -> None:
        if self.aggregate_observer is not None and self.aggregate_budget is not None:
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


def _elapsed_ms(started_at: float) -> float:
    return round((time.monotonic() - started_at) * 1000, 3)


def _record_model_call(
    observer,
    messages,
    tools,
    **kwargs,
) -> None:
    recorder = getattr(observer, "record_model_call", None)
    if recorder is not None:
        recorder(messages, tools, **kwargs)


def _first_token_ms(started_at: float, first_chunk_at: float | None) -> float | None:
    if first_chunk_at is None:
        return None
    return round((first_chunk_at - started_at) * 1000, 3)
