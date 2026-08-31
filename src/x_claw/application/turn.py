"""Public single-turn use case and compatibility adapters."""

from __future__ import annotations

from ..agents import AgentSpec
from ..config import AppConfig
from ..core.budget import BudgetLimits, BudgetTracker
from ..core.models import Message
from ..memory import MemoryExtractor
from ..storage import (
    MemoryStore,
    RunStore,
    SessionStore,
    SummaryStore,
    create_memory_store,
)
from ..tools import ApprovalHandler, ToolRegistry, build_tool_registry
from .turn_models import (
    BudgetScope,
    RunLineage,
    TurnHooks,
    TurnOptions,
    TurnRequest,
    TurnResult,
)
from .turn_pipeline import TurnExecutor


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
    tool_registry: ToolRegistry | None = None,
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
        lineage=RunLineage(parent_run_id, root_run_id, task_id),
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


__all__ = ["TurnExecutor", "TurnResult", "execute_turn", "run_turn"]
