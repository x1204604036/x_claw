"""Multi-Agent conversation use case shared by Web and CLI."""

from __future__ import annotations

import asyncio
from dataclasses import replace

from ..agents import AgentRegistry, AgentTaskResult, MultiAgentSupervisor
from ..config import AppConfig
from ..core.budget import BudgetExceeded, BudgetLimits, BudgetTracker
from ..core.models import Message
from ..observability import RunRecorder
from ..storage import AgentTaskStore, MemoryStore, RunStore, SessionStore, SummaryStore
from ..tools import ApprovalHandler, build_tool_registry
from .turn import TurnExecutor, TurnResult
from .turn_models import BudgetScope, RunLineage, TurnHooks, TurnOptions, TurnRequest

async def execute_multi_run(
    config: AppConfig,
    sessions: SessionStore,
    runs: RunStore,
    memories: MemoryStore,
    summaries: SummaryStore,
    task_store: AgentTaskStore,
    agent_registry: AgentRegistry,
    message: str,
    session_id: str | None,
    supervisor_name: str,
    worker_names: list[str] | None,
    provider_factory=None,
    *,
    turn_executor: TurnExecutor | None = None,
    supervisor_provider: str | None = None,
    supervisor_model: str | None = None,
    interaction_source: str = "cli",
    request_id: str | None = None,
    stream_handler=None,
    event_listener=None,
    web_approval_handler: ApprovalHandler | None = None,
) -> TurnResult:
    turn_executor = turn_executor or TurnExecutor(
        config,
        sessions,
        runs,
        memories,
        summaries,
        build_tool_registry(config),
    )
    if provider_factory is None:
        from ..dependencies import model_service

        provider_factory = lambda _config, name=None, model=None: (
            model_service.get(name, model=model)
        )
    supervisor_spec = agent_registry.get(supervisor_name)
    workers = worker_names or [
        name
        for name in agent_registry.worker_names()
        if name not in {config.default_agent, supervisor_name}
    ]
    if not workers:
        raise SystemExit("没有可用 Worker，请在 config.toml 中定义或传入 --worker")
    for name in workers:
        agent_registry.get(name)

    session_id = sessions.ensure(session_id, title=f"multi: {message[:72]}")
    provider = provider_factory(
        config,
        supervisor_provider or supervisor_spec.provider,
        model=(
            supervisor_model
            or (
                supervisor_spec.model
                if supervisor_provider in {None, supervisor_spec.provider}
                else None
            )
        ),
    )
    root_run_id = runs.start(
        session_id,
        provider.name,
        provider.model,
        agent_name=supervisor_spec.name,
        request_id=request_id,
    )
    recorder = RunRecorder(
        session_id,
        root_run_id,
        sessions,
        runs,
        config.workspace / "logs",
        request_id=request_id,
        provider=provider.name,
        model=provider.model,
        source=interaction_source,
        agent_name=supervisor_spec.name,
        event_listener=event_listener,
    )
    recorder.emit(
        "run.started",
        {
            "provider": provider.name,
            "model": provider.model,
            "agent": supervisor_spec.name,
            "root_run_id": root_run_id,
            "mode": "multi_agent",
            "request_id": request_id,
        },
    )
    recorder.emit(
        "model.selected",
        {"provider": provider.name, "model": provider.model},
    )
    recorder.record_message(Message(role="user", content=message))

    async def run_worker(
        task,
        worker_limits: BudgetLimits,
        aggregate_budget: BudgetTracker,
    ) -> AgentTaskResult:
        worker_spec = agent_registry.get(task.assigned_agent)
        worker_provider = provider_factory(
            config,
            worker_spec.provider,
            model=worker_spec.model,
        )
        worker_session = sessions.ensure(
            f"{session_id}:task:{task.id}",
            title=f"{worker_spec.name}: {task.objective[:64]}",
        )
        worker_provider_config = config.providers.get(worker_provider.name)
        effective_limits = replace(
            worker_limits,
            input_cost_per_million=(
                worker_provider_config.input_cost_per_million
                if worker_provider_config
                else 0
            ),
            output_cost_per_million=(
                worker_provider_config.output_cost_per_million
                if worker_provider_config
                else 0
            ),
        )
        turn = await turn_executor.execute(
            TurnRequest(
                session_id=worker_session,
                request_id=request_id,
                query=task.objective,
                history=None,
                agent_spec=worker_spec,
                provider=worker_provider,
                interaction_source="multi_agent_worker",
            ),
            hooks=TurnHooks(
                event_listener=event_listener,
                approval_handler=web_approval_handler,
            ),
            options=TurnOptions(
                lineage=RunLineage(
                    parent_run_id=root_run_id,
                    root_run_id=root_run_id,
                    task_id=task.id,
                ),
                budget=BudgetScope(
                    limits=effective_limits,
                    aggregate_budget=aggregate_budget,
                    aggregate_observer=recorder,
                    aggregate_context={
                        "stage": "worker",
                        "task_id": task.id,
                        "assigned_agent": task.assigned_agent,
                    },
                ),
            ),
        )
        return AgentTaskResult(
            task_id=task.id,
            assigned_agent=task.assigned_agent,
            status="completed",
            summary=turn.answer,
            child_run_id=turn.run_id,
        )

    supervisor_provider_config = config.providers.get(provider.name)
    supervisor = MultiAgentSupervisor(
        provider,
        agent_registry,
        task_store,
        recorder,
        root_run_id=root_run_id,
        worker_names=workers,
        worker_runner=run_worker,
        max_tasks=config.max_worker_tasks,
        max_concurrency=config.max_worker_concurrency,
        worker_timeout_seconds=config.worker_timeout_seconds,
        stream_handler=stream_handler,
        budget_limits=BudgetLimits(
            max_duration_seconds=config.run_timeout_seconds,
            max_model_requests=config.max_model_requests_per_run,
            max_tool_calls=config.max_tool_calls_per_run,
            max_total_tokens=config.max_total_tokens_per_run,
            max_estimated_cost_usd=config.max_estimated_cost_usd,
            input_cost_per_million=(
                supervisor_provider_config.input_cost_per_million
                if supervisor_provider_config
                else 0
            ),
            output_cost_per_million=(
                supervisor_provider_config.output_cost_per_million
                if supervisor_provider_config
                else 0
            ),
        ),
    )
    try:
        async with asyncio.timeout(config.run_timeout_seconds):
            result = await supervisor.run(message)
    except TimeoutError as exc:
        recorder.emit(
            "multi_agent.budget.exceeded",
            {
                "stage": "root",
                "dimension": "duration_seconds",
                "limit": config.run_timeout_seconds,
                "actual": config.run_timeout_seconds,
            },
        )
        recorder.emit(
            "run.failed",
            {"error": "BudgetExceeded", "message": "多 Agent 根任务执行超时"},
        )
        runs.finish(
            root_run_id,
            status="budget_exceeded",
            error="BudgetExceeded: duration_seconds",
        )
        raise RuntimeError("多 Agent 根任务执行超时") from exc
    except asyncio.CancelledError:
        recorder.emit(
            "run.cancelled",
            {"reason": "user_cancelled", "cancelled_at": "multi_agent"},
        )
        runs.finish(root_run_id, status="cancelled", error="user_cancelled")
        raise
    except BudgetExceeded as exc:
        recorder.emit(
            "run.failed",
            {
                "error": type(exc).__name__,
                "message": str(exc),
                "dimension": exc.dimension,
            },
        )
        runs.finish(
            root_run_id,
            status="budget_exceeded",
            error=f"{type(exc).__name__}: {exc}",
        )
        raise
    except Exception as exc:
        recorder.emit(
            "run.failed",
            {"error": type(exc).__name__, "message": str(exc)},
        )
        runs.finish(
            root_run_id,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
        )
        raise
    recorder.emit("run.completed", {"result": result.answer})
    recorder.record_message(Message(role="assistant", content=result.answer))
    runs.finish(root_run_id, status="completed")
    turn = TurnResult(
        result.answer,
        session_id,
        root_run_id,
        recorder.system_log_path,
        recorder.model_log_path,
    )
    return turn


async def run_multi_agent(
    message: str,
    session_id: str | None,
    supervisor_name: str,
    worker_names: list[str] | None,
    **options,
) -> TurnResult:
    """Run a multi-Agent task using directly named application services."""
    from ..dependencies import (
        agent_service,
        agent_task_store,
        config,
        memory_store,
        run_service,
        session_service,
        summary_service,
        turn_executor,
    )

    return await execute_multi_run(
        config,
        session_service,
        run_service,
        memory_store,
        summary_service,
        agent_task_store,
        agent_service,
        message,
        session_id,
        supervisor_name,
        worker_names,
        None,
        turn_executor=turn_executor,
        **options,
    )
