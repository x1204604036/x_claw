from __future__ import annotations

import asyncio
import json
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .loop_hooks import (
    AgentLoopHooks,
    ModelErrorHookContext,
    ModelRequestHookContext,
    StepHookContext,
    ToolCallHookContext,
    ToolResultHookContext,
    TurnEndHookContext,
)
from .budget import BudgetExceeded, BudgetLimits, BudgetTracker
from .context import ContextCompactor
from .events import AgentEvent, EventType, NullObserver, RuntimeObserver, emit_agent_event
from .models import Message, ModelResponse, ToolCall
from .model_invoker import (
    ModelInvocationHooks,
    ModelInvocationRequest,
    ModelInvoker,
    ModelStreamEvents,
    invocation_failure,
)
from .protocols import LLMProvider
from .streaming import StreamHandler
from ..providers.errors import ProviderError, ProviderResponseError
from ..prompts.agents import ASSISTANT_SYSTEM_PROMPT
from ..tools.context import ToolContext
from ..tools.executor import ToolExecutor
from ..tools.policy import ToolPolicy
from ..tools.registry import ToolRegistry


class StepLimitExceeded(RuntimeError):
    pass


class AgentLoop:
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
        hooks: AgentLoopHooks | None = None,
        context_compactor: ContextCompactor | None = None,
        fallback_providers: Sequence[LLMProvider] = (),
        steer_supplier: Callable[[], Sequence[str]] | None = None,
        model_invoker: ModelInvoker | None = None,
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
        self.budget = BudgetTracker(self.budget_limits)
        self.aggregate_budget = aggregate_budget
        self.aggregate_observer = aggregate_observer
        self.aggregate_context = aggregate_context or {}
        self.aggregate_input_cost_per_million = aggregate_input_cost_per_million
        self.aggregate_output_cost_per_million = aggregate_output_cost_per_million
        self.hooks = hooks or AgentLoopHooks()
        self.context_compactor = context_compactor
        self.fallback_providers = tuple(fallback_providers)
        self._fallback_index = 0
        self.steer_supplier = steer_supplier
        self.model_invoker = model_invoker or ModelInvoker()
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
        system_prompt: str = ASSISTANT_SYSTEM_PROMPT,
        observer: RuntimeObserver | None = None,
        stream_handler: StreamHandler | None = None,
    ) -> tuple[str, list[Message]]:
        observer = observer or NullObserver()
        started_at = time.monotonic()
        messages = list(history or [])
        emit_agent_event(
            observer,
            AgentEvent.create(
                EventType.TURN_STARTED,
                {
                    "status": "running",
                    "history_messages": len(messages),
                    "max_steps": self.max_steps,
                },
            ),
        )
        if not messages or messages[0].role != "system":
            messages.insert(0, Message(role="system", content=system_prompt))
        user_message = Message(role="user", content=user_input)
        messages.append(user_message)
        observer.emit("query.received", {"query": user_input})
        observer.record_message(user_message)
        self.budget = BudgetTracker(self.budget_limits)
        budget = self.budget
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
            step_started_at = time.monotonic()
            if self.steer_supplier is not None:
                for steer in self.steer_supplier():
                    steer_message = Message(role="user", content=f"[steer] {steer}")
                    messages.append(steer_message)
                    observer.record_message(steer_message, step=step)
                    observer.emit(
                        "inbox.steer.consumed",
                        {"message": steer},
                        step=step,
                    )
            tool_schemas = self.tools.schemas(self.tool_executor.available_tools)
            await self.hooks.before_step(
                StepHookContext(step, tuple(messages), tuple(tool_schemas))
            )
            model_snapshot = _capture_model_request(
                observer,
                messages,
                tool_schemas,
                step=step,
                stage="agent_loop",
                provider=self.provider.name,
                model=self.provider.model,
            )
            emit_agent_event(
                observer,
                AgentEvent.create(
                    EventType.STEP_STARTED,
                    {
                        "status": "running",
                        "message_count": len(messages),
                        "tool_count": len(tool_schemas),
                        "model_call_id": (
                            model_snapshot.model_call_id
                            if model_snapshot is not None
                            else None
                        ),
                    },
                    step=step,
                ),
            )
            observer.emit(
                "reasoning.summary",
                {
                    "phase": "context",
                    "summary": (
                        f"第 {step} 步：已准备 {len(messages)} 条上下文消息，"
                        f"可使用 {len(tool_schemas)} 个工具。"
                    ),
                },
                step=step,
            )
            observer.emit(
                "context.prepared",
                {"message_count": len(messages), "tool_count": len(tool_schemas)},
                step=step,
            )
            observer.emit(
                "model.requested",
                {
                    "provider": self.provider.name,
                    "model": self.provider.model,
                    "model_call_id": (
                        model_snapshot.model_call_id if model_snapshot is not None else None
                    ),
                },
                step=step,
            )
            response, model_duration_ms = await self._request_model(
                messages,
                tool_schemas,
                observer,
                budget,
                step=step,
                step_started_at=step_started_at,
                turn_started_at=started_at,
                model_snapshot=model_snapshot,
                stream_handler=stream_handler,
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
                    "duration_ms": model_duration_ms,
                },
                step=step,
            )
            observer.record_message(assistant_message, step=step)

            if not assistant_message.tool_calls:
                answer = assistant_message.content or ""
                observer.emit(
                    "reasoning.summary",
                    {
                        "phase": "answer",
                        "summary": "模型已根据当前上下文生成最终答复。",
                    },
                    step=step,
                )
                observer.emit(
                    "query.completed",
                    {
                        "result": answer,
                        "duration_ms": _elapsed_ms(started_at),
                    },
                    step=step,
                )
                _emit_step_ended(
                    observer,
                    step,
                    step_started_at,
                    status="completed",
                    tool_call_count=0,
                )
                await self.hooks.before_turn_end(
                    TurnEndHookContext(status="completed", steps=step, answer=answer)
                )
                _emit_turn_ended(
                    observer,
                    started_at,
                    status="completed",
                    steps=step,
                )
                return answer, messages

            await self._execute_tool_calls(
                assistant_message.tool_calls,
                messages,
                observer,
                budget,
                step=step,
                step_started_at=step_started_at,
                turn_started_at=started_at,
            )

        error = StepLimitExceeded(f"Agent 超过最大执行步数: {self.max_steps}")
        await self.hooks.before_turn_end(
            TurnEndHookContext(status="failed", steps=self.max_steps, error=error)
        )
        _emit_turn_ended(
            observer,
            started_at,
            status="failed",
            steps=self.max_steps,
            error=type(error).__name__,
        )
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

    async def _request_model(
        self,
        messages: list[Message],
        tool_schemas: Sequence[dict[str, Any]],
        observer: RuntimeObserver,
        budget: BudgetTracker,
        *,
        step: int,
        step_started_at: float,
        turn_started_at: float,
        model_snapshot: Any,
        stream_handler: StreamHandler | None,
    ) -> tuple[ModelResponse, float]:
        current_stage = "agent_loop"
        fallback_from = None
        fallback_reason = None

        async def before_call(snapshot) -> None:
            budget.before_model()
            self._aggregate_before_model()
            await self.hooks.before_model_request(
                ModelRequestHookContext(
                    step=step,
                    provider=self.provider.name,
                    model=self.provider.model,
                    messages=tuple(messages),
                    tool_schemas=tuple(tool_schemas),
                    model_call_id=(
                        snapshot.model_call_id if snapshot is not None else None
                    ),
                )
            )

        async def after_call(response: ModelResponse) -> None:
            self._aggregate_after_model(response.usage)
            budget.after_model(response.usage)
            observer.emit("budget.usage", budget.snapshot(), step=step)

        try:
            while True:
                try:
                    invocation = await self.model_invoker.invoke(
                        ModelInvocationRequest(
                            provider=self.provider,
                            messages=tuple(messages),
                            tools=tuple(tool_schemas),
                            observer=observer,
                            stage=current_stage,
                            step=step,
                            snapshot=model_snapshot,
                            fallback_from=fallback_from,
                            fallback_reason=fallback_reason,
                        ),
                        hooks=ModelInvocationHooks(
                            before_call=before_call,
                            after_call=after_call,
                            stream_handler=stream_handler,
                            validate_response=_raise_for_empty_length_response,
                        ),
                        stream_events=(
                            ModelStreamEvents(prefix="model.stream")
                            if stream_handler is not None
                            else None
                        ),
                    )
                    return invocation.response, invocation.duration_ms
                except ProviderResponseError as exc:
                    failure = invocation_failure(exc)
                    can_compact = (
                        self.context_compactor is not None
                        and (failure is None or failure.chunk_count == 0)
                        and _is_context_overflow(exc)
                    )
                    if can_compact:
                        compaction = self.context_compactor.compact(
                            messages,
                            reason="provider_overflow",
                        )
                        if (
                            compaction.dropped_count == 0
                            and compaction.trimmed_tool_results == 0
                        ):
                            raise
                        messages[:] = compaction.messages
                        observer.emit(
                            "context.overflow.recovered",
                            {
                                "reason": compaction.reason,
                                "dropped_messages": compaction.dropped_count,
                                "trimmed_tool_results": compaction.trimmed_tool_results,
                                "estimated_tokens": compaction.estimated_tokens,
                            },
                            step=step,
                        )
                        current_stage = "agent_loop_overflow_retry"
                        model_snapshot = _capture_model_request(
                            observer,
                            messages,
                            tool_schemas,
                            step=step,
                            stage=current_stage,
                            provider=self.provider.name,
                            model=self.provider.model,
                        )
                        observer.emit(
                            "model.requested",
                            {
                                "provider": self.provider.name,
                                "model": self.provider.model,
                                "reason": "provider_overflow",
                                "model_call_id": (
                                    model_snapshot.model_call_id
                                    if model_snapshot is not None
                                    else None
                                ),
                            },
                            step=step,
                        )
                        continue
                    previous_model = self._switch_to_fallback(
                        exc,
                        failure,
                        observer,
                        step,
                    )
                    if previous_model is None:
                        raise
                    fallback_from, fallback_reason, model_snapshot = self._fallback_request(
                        exc,
                        previous_model,
                        observer,
                        messages,
                        tool_schemas,
                        step,
                    )
                    current_stage = "agent_loop_fallback"
                except ProviderError as exc:
                    failure = invocation_failure(exc)
                    previous_model = self._switch_to_fallback(
                        exc,
                        failure,
                        observer,
                        step,
                    )
                    if previous_model is None:
                        raise
                    fallback_from, fallback_reason, model_snapshot = self._fallback_request(
                        exc,
                        previous_model,
                        observer,
                        messages,
                        tool_schemas,
                        step,
                    )
                    current_stage = "agent_loop_fallback"
        except BudgetExceeded as exc:
            await self.hooks.before_turn_end(
                TurnEndHookContext(status="failed", steps=step, error=exc)
            )
            _emit_step_ended(
                observer,
                step,
                step_started_at,
                status="failed",
                error=type(exc).__name__,
            )
            _emit_turn_ended(
                observer,
                turn_started_at,
                status="failed",
                steps=step,
                error=type(exc).__name__,
            )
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
        except asyncio.CancelledError as exc:
            await self.hooks.before_turn_end(
                TurnEndHookContext(status="cancelled", steps=step, error=exc)
            )
            _emit_step_ended(
                observer,
                step,
                step_started_at,
                status="cancelled",
                error="CancelledError",
            )
            _emit_turn_ended(
                observer,
                turn_started_at,
                status="cancelled",
                steps=step,
                error="CancelledError",
            )
            raise
        except Exception as exc:
            await self.hooks.on_model_error(
                ModelErrorHookContext(
                    step=step,
                    provider=self.provider.name,
                    model=self.provider.model,
                    error=exc,
                )
            )
            await self.hooks.before_turn_end(
                TurnEndHookContext(status="failed", steps=step, error=exc)
            )
            _emit_step_ended(
                observer,
                step,
                step_started_at,
                status="failed",
                error=type(exc).__name__,
            )
            _emit_turn_ended(
                observer,
                turn_started_at,
                status="failed",
                steps=step,
                error=type(exc).__name__,
            )
            failure_payload = {
                "error": type(exc).__name__,
                "message": str(exc),
            }
            invocation = invocation_failure(exc)
            if invocation is not None:
                failure_payload["duration_ms"] = invocation.duration_ms
            for attribute in ("category", "retryable", "status_code", "attempts"):
                value = getattr(exc, attribute, None)
                if value is not None:
                    failure_payload[attribute] = value
            failure_payload["retry_count"] = max(
                int(failure_payload.get("attempts", 1)) - 1,
                0,
            )
            observer.emit("model.failed", failure_payload, step=step)
            raise

    def _switch_to_fallback(
        self,
        error: ProviderError,
        failure,
        observer: RuntimeObserver,
        step: int,
    ) -> str | None:
        if failure is not None and failure.chunk_count:
            return None
        fallback = self._next_fallback(error)
        if fallback is None:
            return None
        previous_provider = self.provider
        self.provider = fallback
        observer.emit(
            "model.transition",
            {
                "from_provider": previous_provider.name,
                "from_model": previous_provider.model,
                "to_provider": fallback.name,
                "to_model": fallback.model,
                "reason": error.category,
                "attempt": self._fallback_index,
            },
            step=step,
        )
        return previous_provider.model

    def _fallback_request(
        self,
        error: ProviderError,
        previous_model: str,
        observer: RuntimeObserver,
        messages: Sequence[Message],
        tool_schemas: Sequence[dict[str, Any]],
        step: int,
    ) -> tuple[str, str, Any]:
        snapshot = _capture_model_request(
            observer,
            messages,
            tool_schemas,
            step=step,
            stage="agent_loop_fallback",
            provider=self.provider.name,
            model=self.provider.model,
            fallback_from=previous_model,
            fallback_reason=error.category,
        )
        observer.emit(
            "model.requested",
            {
                "provider": self.provider.name,
                "model": self.provider.model,
                "reason": error.category,
                "model_call_id": (
                    snapshot.model_call_id if snapshot is not None else None
                ),
            },
            step=step,
        )
        return previous_model, error.category, snapshot

    async def _execute_tool_calls(
        self,
        tool_calls: Sequence[ToolCall],
        messages: list[Message],
        observer: RuntimeObserver,
        budget: BudgetTracker,
        *,
        step: int,
        step_started_at: float,
        turn_started_at: float,
    ) -> None:
        tool_names = ", ".join(call.name for call in tool_calls)
        observer.emit(
            "reasoning.summary",
            {
                "phase": "tool_selection",
                "summary": f"模型选择调用工具：{tool_names}。",
            },
            step=step,
        )
        for call in tool_calls:
            await self.hooks.before_tool_call(ToolCallHookContext(step, call))
            try:
                budget.before_tool()
                self._aggregate_before_tool()
            except BudgetExceeded as exc:
                await self.hooks.before_turn_end(
                    TurnEndHookContext(status="failed", steps=step, error=exc)
                )
                _emit_step_ended(
                    observer,
                    step,
                    step_started_at,
                    status="failed",
                    error=type(exc).__name__,
                )
                _emit_turn_ended(
                    observer,
                    turn_started_at,
                    status="failed",
                    steps=step,
                    error=type(exc).__name__,
                )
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
            emit_agent_event(
                observer,
                AgentEvent.create(
                    EventType.TOOL_STARTED,
                    {
                        "tool_call_id": call.id,
                        "name": call.name,
                        "arguments": call.arguments,
                    },
                    step=step,
                ),
            )
            tool_started_at = time.monotonic()
            try:
                outcome = await self.tool_executor.execute_outcome(
                    call,
                    observer,
                    step=step,
                )
                result = outcome.model_content
                payload = {"ok": True, "result": result}
                await self.hooks.after_tool_call(
                    ToolResultHookContext(
                        step=step,
                        tool_call=call,
                        success=True,
                        result=result,
                    )
                )
                emit_agent_event(
                    observer,
                    AgentEvent.create(
                        EventType.TOOL_COMPLETED,
                        {
                            "tool_call_id": call.id,
                            "name": call.name,
                            "result": outcome.display_data,
                            "model_content": outcome.model_content,
                            "duration_ms": outcome.duration_ms,
                        },
                        step=step,
                    ),
                )
                observer.emit(
                    "reasoning.summary",
                    {
                        "phase": "tool_result",
                        "summary": (
                            f"工具 {call.name} 已完成，结果会加入上下文，"
                            "供模型生成下一步答复。"
                        ),
                    },
                    step=step,
                )
            except asyncio.CancelledError:
                cancelled = asyncio.CancelledError()
                await self.hooks.after_tool_call(
                    ToolResultHookContext(
                        step=step,
                        tool_call=call,
                        success=False,
                        error=cancelled,
                    )
                )
                await self.hooks.before_turn_end(
                    TurnEndHookContext(
                        status="cancelled",
                        steps=step,
                        error=cancelled,
                    )
                )
                emit_agent_event(
                    observer,
                    AgentEvent.create(
                        EventType.TOOL_CANCELLED,
                        {
                            "tool_call_id": call.id,
                            "name": call.name,
                            "cancelled_at": "tool_execution",
                            "duration_ms": _elapsed_ms(tool_started_at),
                        },
                        step=step,
                    ),
                )
                _emit_step_ended(
                    observer,
                    step,
                    step_started_at,
                    status="cancelled",
                    error="CancelledError",
                )
                _emit_turn_ended(
                    observer,
                    turn_started_at,
                    status="cancelled",
                    steps=step,
                    error="CancelledError",
                )
                raise
            except Exception as exc:
                payload = {
                    "ok": False,
                    "error": type(exc).__name__,
                    "message": str(exc),
                }
                await self.hooks.after_tool_call(
                    ToolResultHookContext(
                        step=step,
                        tool_call=call,
                        success=False,
                        error=exc,
                    )
                )
                emit_agent_event(
                    observer,
                    AgentEvent.create(
                        EventType.TOOL_FAILED,
                        {
                            "tool_call_id": call.id,
                            "name": call.name,
                            "error": type(exc).__name__,
                            "message": str(exc),
                            "duration_ms": _elapsed_ms(tool_started_at),
                        },
                        step=step,
                    ),
                )
            tool_message = Message(
                role="tool",
                content=json.dumps(payload, ensure_ascii=False, default=str),
                tool_call_id=call.id,
                name=call.name,
            )
            messages.append(tool_message)
            observer.record_message(tool_message, step=step)
        _emit_step_ended(
            observer,
            step,
            step_started_at,
            status="continued",
            tool_call_count=len(tool_calls),
        )

    def _aggregate_before_model(self) -> None:
        if self.aggregate_budget is None:
            return
        try:
            self.aggregate_budget.before_model()
        except BudgetExceeded as exc:
            self._emit_aggregate_exceeded(exc)
            raise

    def _next_fallback(self, error: ProviderError) -> LLMProvider | None:
        if not error.retryable or self._fallback_index >= len(self.fallback_providers):
            return None
        provider = self.fallback_providers[self._fallback_index]
        self._fallback_index += 1
        return provider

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


def _emit_step_ended(
    observer,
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
    observer,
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


def _capture_model_request(
    observer,
    messages,
    tools,
    *,
    step: int | None,
    stage: str,
    provider: str,
    model: str,
    fallback_from: str | None = None,
    fallback_reason: str | None = None,
):
    capture = getattr(observer, "capture_model_request", None)
    if capture is None:
        return None
    return capture(
        messages,
        tools,
        step=step,
        stage=stage,
        provider=provider,
        model=model,
        fallback_from=fallback_from,
        fallback_reason=fallback_reason,
    )


def _is_context_overflow(error: ProviderResponseError) -> bool:
    message = str(error).lower()
    markers = (
        "context_length_exceeded",
        "context window",
        "maximum context",
        "prompt is too long",
        "上下文已满",
        "上下文长度",
    )
    return error.status_code in {400, 413} and any(
        marker in message for marker in markers
    )


def _raise_for_empty_length_response(response: ModelResponse) -> None:
    if (
        response.finish_reason == "length"
        and not (response.message.content or "").strip()
        and not response.message.tool_calls
    ):
        raise ProviderResponseError(
            "模型上下文已满，未生成可见回复；请缩短上下文或增大模型上下文窗口",
            status_code=400,
        )


# Compatibility for existing integrations. New application code uses AgentLoop.
ReActAgent = AgentLoop
