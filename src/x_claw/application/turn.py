"""Single-Agent conversation use case shared by every entry point."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from ..agents import AgentSpec
from ..agents.loop import AgentLoop
from ..config import AppConfig
from ..core.budget import BudgetLimits, BudgetTracker
from ..core.context import ContextCompactor
from ..core.models import Message
from ..memory import MemoryExtractor
from ..observability import RunRecorder
from ..prompts import ASSISTANT_SYSTEM_PROMPT, assemble_system_prompt
from ..storage import (
    MemoryStore,
    RunStore,
    SessionStore,
    SummaryStore,
    create_memory_store,
)
from ..tools import (
    ApprovalHandler,
    ToolContext,
    ToolPipeline,
    ToolPolicy,
    ToolRegistry,
    build_tool_registry,
)
from .context import extract_memory_candidates, select_skills, update_summary
from .turn_models import BudgetScope, RunLineage, TurnHooks, TurnOptions, TurnRequest


@dataclass(frozen=True, slots=True)
class TurnResult:
    answer: str
    session_id: str
    run_id: str
    log_path: Path
    model_log_path: Path | None = None


class TurnExecutor:
    """Execute resolved turns using dependencies fixed for the app lifetime."""

    def __init__(
        self,
        config: AppConfig,
        sessions: SessionStore,
        runs: RunStore,
        memories: MemoryStore,
        summaries: SummaryStore,
        tools: ToolRegistry,
        *,
        memory_extractor: MemoryExtractor | None = None,
    ) -> None:
        self.config = config
        self.sessions = sessions
        self.runs = runs
        self.memories = memories
        self.summaries = summaries
        self.tools = tools
        self.memory_extractor = memory_extractor

    async def execute(
        self,
        request: TurnRequest,
        *,
        hooks: TurnHooks | None = None,
        options: TurnOptions | None = None,
    ) -> TurnResult:
        hooks = hooks or TurnHooks()
        options = options or TurnOptions()
        return await _execute_resolved_turn(self, request, hooks, options)


async def _execute_resolved_turn(
    executor: TurnExecutor,
    request: TurnRequest,
    hooks: TurnHooks,
    options: TurnOptions,
) -> TurnResult:
    config = executor.config
    sessions = executor.sessions
    runs = executor.runs
    memory_store = executor.memories
    summary_store = executor.summaries
    tool_registry = executor.tools
    memory_extractor = executor.memory_extractor
    provider = request.provider
    session_id = request.session_id
    message = request.query
    history = request.history
    agent_spec = request.agent_spec
    request_id = request.request_id
    fallback_providers = request.fallback_providers
    model_selection = request.model_selection
    followups = request.followups
    interaction_source = request.interaction_source
    intent = request.intent
    approval_handler = hooks.approval_handler
    stream_handler = hooks.stream_handler
    event_listener = hooks.event_listener
    steer_supplier = hooks.steer_supplier
    cancel_reason_supplier = hooks.cancel_reason_supplier
    lineage = options.lineage
    parent_run_id = lineage.parent_run_id
    root_run_id = lineage.root_run_id
    task_id = lineage.task_id
    budget = options.budget
    budget_limits = budget.limits
    aggregate_budget = budget.aggregate_budget
    aggregate_observer = budget.aggregate_observer
    aggregate_context = dict(budget.aggregate_context)
    run_id = runs.start(
        session_id,
        provider.name,
        provider.model,
        parent_run_id=parent_run_id,
        root_run_id=root_run_id,
        task_id=task_id,
        agent_name=agent_spec.name if agent_spec else None,
        request_id=request_id,
    )
    owner_task = asyncio.current_task()
    if owner_task is not None:
        def finish_abandoned_run(completed_task: asyncio.Task) -> None:
            if completed_task.cancelled():
                status = "cancelled"
                error = "task_cancelled_before_run_cleanup"
            else:
                task_error = completed_task.exception()
                status = "failed"
                error = (
                    f"{type(task_error).__name__}: {task_error}"
                    if task_error is not None
                    else "execution_ended_without_terminal_status"
                )
            try:
                runs.finish_if_running(run_id, status=status, error=error)
            except Exception:
                # The owning process may already be tearing down its database.
                # Startup recovery handles any row that remains running.
                return

        owner_task.add_done_callback(finish_abandoned_run)
    recorder = RunRecorder(
        session_id,
        run_id,
        sessions,
        runs,
        config.workspace / "logs",
        request_id=request_id,
        provider=provider.name,
        model=provider.model,
        source=interaction_source,
        agent_name=agent_spec.name if agent_spec else None,
        event_listener=event_listener,
    )
    recorder.emit(
        "run.started",
        {
            "provider": provider.name,
            "model": provider.model,
            "agent": agent_spec.name if agent_spec else None,
            "parent_run_id": parent_run_id,
            "root_run_id": root_run_id or run_id,
            "task_id": task_id,
            "request_id": request_id,
        },
    )
    recorder.emit(
        "model.selected",
        {
            "provider": provider.name,
            "model": provider.model,
            "source": (
                model_selection.source
                if model_selection is not None
                else "direct"
            ),
        },
    )
    if agent_spec is not None:
        recorder.emit("agent.resolved", agent_spec.resolution_snapshot())
    followup_messages = []
    for followup in followups:
        followup_message = Message(role="user", content=f"[followup] {followup}")
        followup_messages.append(followup_message)
        recorder.record_message(followup_message)
        recorder.emit("inbox.followup.consumed", {"message": followup})
    if intent is not None:
        recorder.emit(
            "intent.detected",
            {
                "name": intent.name,
                "recommended_agent": intent.recommended_agent,
                "reason": intent.reason,
            },
        )
    tools = tool_registry
    policy_rules = dict(config.tool_policy)
    if agent_spec:
        allowed_tools = set(agent_spec.tools)
        policy_rules.update(agent_spec.tool_policy)
        for tool_name in tools.names() - allowed_tools:
            policy_rules[tool_name] = "deny"
    policy = ToolPolicy(policy_rules)
    tool_pipeline = ToolPipeline(
        tools,
        policy,
        ToolContext(
            session_id=session_id,
            run_id=run_id,
            workspace=config.tool_workspace,
            artifact_dir=config.workspace / "artifacts",
            timeout_seconds=config.tool_timeout_seconds,
            max_result_chars=config.max_tool_result_chars,
            max_file_read_bytes=config.max_file_read_bytes,
            max_search_results=config.max_search_results,
            approval_handler=approval_handler,
        ),
    )
    provider_config = config.providers.get(provider.name)
    provider_context_window = (
        provider_config.context_window
        if provider_config
        else config.max_context_tokens
    )
    reserved_output_tokens = (
        provider_config.max_output_tokens if provider_config else 1024
    )
    effective_context_tokens = min(
        config.max_context_tokens,
        max(1, provider_context_window - reserved_output_tokens),
    )
    context_compactor = ContextCompactor(
        max_messages=config.max_context_messages,
        max_tokens=effective_context_tokens,
        max_tool_result_chars=min(config.max_tool_result_chars, 4000),
    )
    agent_loop = AgentLoop(
        provider,
        tools,
        max_steps=agent_spec.max_steps if agent_spec else config.max_steps,
        tool_executor=tool_pipeline,
        budget_limits=budget_limits
        or BudgetLimits(
            max_duration_seconds=config.run_timeout_seconds,
            max_model_requests=config.max_model_requests_per_run,
            max_tool_calls=config.max_tool_calls_per_run,
            max_total_tokens=config.max_total_tokens_per_run,
            max_estimated_cost_usd=config.max_estimated_cost_usd,
            input_cost_per_million=(
                provider_config.input_cost_per_million if provider_config else 0
            ),
            output_cost_per_million=(
                provider_config.output_cost_per_million if provider_config else 0
            ),
        ),
        aggregate_budget=aggregate_budget,
        aggregate_observer=aggregate_observer,
        aggregate_context=aggregate_context,
        aggregate_input_cost_per_million=(
            provider_config.input_cost_per_million if provider_config else 0
        ),
        aggregate_output_cost_per_million=(
            provider_config.output_cost_per_million if provider_config else 0
        ),
        context_compactor=context_compactor,
        fallback_providers=fallback_providers,
        steer_supplier=steer_supplier,
    )
    selected_skills = select_skills(
        config,
        tools,
        message,
        recorder,
        available_tools=tool_pipeline.available_tools,
        allowed_skills=set(agent_spec.skills) if agent_spec else None,
    )
    loaded_history = (
        [*history, *followup_messages]
        if history is not None
        else sessions.get_messages(session_id)
    )
    selection = context_compactor.compact(
        loaded_history,
        current_query=message,
        reason="threshold",
    )
    recorder.emit(
        "context.history.loaded",
        {
            "loaded_messages": selection.loaded_count,
            "selected_messages": selection.selected_count,
            "dropped_messages": selection.dropped_count,
            "estimated_tokens": selection.estimated_tokens,
            "max_context_messages": config.max_context_messages,
            "max_context_tokens": config.max_context_tokens,
            "provider_context_window": provider_context_window,
            "reserved_output_tokens": reserved_output_tokens,
            "effective_context_tokens": effective_context_tokens,
            "trimmed_tool_results": selection.trimmed_tool_results,
        },
    )
    if selection.trimmed_tool_results:
        recorder.emit(
            "context.tool_results.compacted",
            {
                "trimmed_tool_results": selection.trimmed_tool_results,
                "reason": selection.reason,
            },
        )
    if selection.dropped_count:
        recorder.emit(
            "context.history.trimmed",
            {
                "dropped_messages": selection.dropped_count,
                "reason": "context_budget",
            },
        )
    summary = update_summary(
        sessions,
        summary_store,
        session_id,
        selection.dropped_count,
        recorder,
        summary_max_chars=config.summary_max_chars,
    )
    if summary:
        recorder.emit(
            "summary.injected",
            {
                "covered_message_id": summary["covered_message_id"],
                "version": summary["version"],
            },
        )

    memory_scope = agent_spec.memory_scope if agent_spec else "shared"
    memory_enabled = memory_scope != "none"
    memory_session_id = session_id if memory_scope == "session" else None
    recalled_memories = []
    recorder.emit(
        "memory.search.started",
        {
            "query": message,
            "limit": config.memory_search_limit,
            "enabled": memory_enabled,
            "scope": memory_scope,
            "session_id": memory_session_id,
            "preloaded": False,
            **memory_store.search_profile(),
        },
    )
    if memory_enabled:
        recalled_memories = memory_store.search(
            message,
            limit=config.memory_search_limit,
            scope=memory_scope,
            session_id=memory_session_id,
        )
    recorder.emit(
        "memory.search.completed",
        {
            "count": len(recalled_memories),
            "scope": memory_scope,
            "session_id": memory_session_id,
            "preloaded": False,
            "results": [
                {
                    "memory_id": item.id,
                    "kind": item.kind,
                    "content": item.content,
                    "score": item.score,
                    "keyword_score": item.keyword_score,
                    "vector_score": item.vector_score,
                    "importance_score": item.importance_score,
                    "recency_score": item.recency_score,
                    "source_session_id": item.source_session_id,
                    "source_run_id": item.source_run_id,
                }
                for item in recalled_memories
            ],
        },
    )
    for recalled in recalled_memories:
        memory_store.record_usage(recalled, run_id, message)
    if recalled_memories:
        recorder.emit(
            "memory.injected",
            {
                "memory_ids": [item.id for item in recalled_memories],
                "scope": memory_scope,
            },
        )
    prompt_assembly = assemble_system_prompt(
        agent_spec.system_prompt if agent_spec else ASSISTANT_SYSTEM_PROMPT,
        summary=summary["content"] if summary else None,
        memories=recalled_memories,
        skills=selected_skills,
    )
    prompt_sections = prompt_assembly.snapshot()
    recorder.set_prompt_sections(prompt_sections)
    recorder.emit(
        "prompt.resolved",
        {
            "sections": prompt_sections,
            "total_chars": len(prompt_assembly.render()),
        },
    )
    system_prompt = prompt_assembly.render()
    try:
        async with asyncio.timeout(config.run_timeout_seconds):
            answer, _history = await agent_loop.run(
                message,
                selection.messages,
                observer=recorder,
                system_prompt=system_prompt,
                stream_handler=stream_handler,
            )
    except TimeoutError as exc:
        recorder.emit(
            "budget.exceeded",
            {
                "dimension": "duration_seconds",
                "limit": config.run_timeout_seconds,
                "actual": config.run_timeout_seconds,
                **agent_loop.budget.snapshot(),
            },
        )
        recorder.emit(
            "run.failed",
            {"error": "BudgetExceeded", "message": "Run 超过最大执行时间"},
        )
        runs.finish(run_id, status="failed", error="BudgetExceeded: duration_seconds")
        raise RuntimeError("Run 超过最大执行时间") from exc
    except asyncio.CancelledError:
        cancel_reason = (
            cancel_reason_supplier() if cancel_reason_supplier is not None else None
        ) or "parent_cancelled"
        recorder.emit(
            "run.cancelled",
            {"reason": cancel_reason, "cancelled_at": "agent_runtime"},
        )
        runs.finish(run_id, status="cancelled", error=cancel_reason)
        raise
    except Exception as exc:
        recorder.emit(
            "run.failed",
            {"error": type(exc).__name__, "message": str(exc)},
        )
        runs.finish(run_id, status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    else:
        if memory_enabled:
            extract_memory_candidates(
                memory_store,
                sessions,
                recorder,
                session_id,
                run_id,
                message,
                scope=memory_scope,
                extractor=memory_extractor,
            )
        recorder.emit("run.completed", {"result": answer})
        runs.finish(run_id, status="completed")
        return TurnResult(
            answer,
            session_id,
            run_id,
            recorder.system_log_path,
            recorder.model_log_path,
        )


async def execute_turn(
    config: AppConfig,
    sessions: SessionStore,
    runs: RunStore,
    provider,
    session_id: str,
    message: str,
    *,
    memory_store: MemoryStore | None = None,
    summary_store: SummaryStore | None = None,
    approval_handler: ApprovalHandler | None = None,
    agent_spec: AgentSpec | None = None,
    parent_run_id: str | None = None,
    root_run_id: str | None = None,
    task_id: str | None = None,
    request_id: str | None = None,
    stream_handler=None,
    event_listener=None,
    memory_extractor: MemoryExtractor | None = None,
    budget_limits: BudgetLimits | None = None,
    aggregate_budget: BudgetTracker | None = None,
    aggregate_observer=None,
    aggregate_context: dict[str, object] | None = None,
    interaction_source: str = "cli",
    intent=None,
    tool_registry=None,
    history: list[Message] | None = None,
    fallback_providers=(),
    model_selection=None,
    followups=(),
    steer_supplier=None,
    cancel_reason_supplier=None,
) -> TurnResult:
    """Compatibility adapter for callers that still pass individual values."""

    memories = memory_store or create_memory_store(config, sessions.database)
    summaries = summary_store or SummaryStore(sessions.database)
    tools = tool_registry or build_tool_registry(config)
    executor = TurnExecutor(
        config,
        sessions,
        runs,
        memories,
        summaries,
        tools,
        memory_extractor=memory_extractor,
    )
    request = TurnRequest(
        session_id=session_id,
        request_id=request_id,
        query=message,
        history=tuple(history) if history is not None else None,
        agent_spec=agent_spec,
        provider=provider,
        fallback_providers=tuple(fallback_providers),
        model_selection=model_selection,
        followups=tuple(followups),
        interaction_source=interaction_source,
        intent=intent,
    )
    hooks = TurnHooks(
        stream_handler=stream_handler,
        event_listener=event_listener,
        approval_handler=approval_handler,
        steer_supplier=steer_supplier,
        cancel_reason_supplier=cancel_reason_supplier,
    )
    options = TurnOptions(
        lineage=RunLineage(
            parent_run_id=parent_run_id,
            root_run_id=root_run_id,
            task_id=task_id,
        ),
        budget=BudgetScope(
            limits=budget_limits,
            aggregate_budget=aggregate_budget,
            aggregate_observer=aggregate_observer,
            aggregate_context=aggregate_context or {},
        ),
    )
    return await executor.execute(request, hooks=hooks, options=options)


async def run_turn(
    session_id: str,
    message: str,
    *,
    provider_name: str | None = None,
    model: str | None = None,
    **options,
) -> TurnResult:
    """Compatibility helper using directly named application services."""
    from ..dependencies import model_service, turn_executor

    provider = model_service.get(provider_name, model=model)
    hooks = options.pop("hooks", None)
    turn_options = options.pop("options", None)
    if options:
        unexpected = ", ".join(sorted(options))
        raise TypeError(f"run_turn 不支持参数: {unexpected}")
    return await turn_executor.execute(
        TurnRequest(
            session_id=session_id,
            request_id=None,
            query=message,
            history=None,
            agent_spec=None,
            provider=provider,
            interaction_source="application",
        ),
        hooks=hooks,
        options=turn_options,
    )
