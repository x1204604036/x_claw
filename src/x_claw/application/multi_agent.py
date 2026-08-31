"""Multi-Agent conversation use case shared by Web and CLI."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from dataclasses import replace

from ..agents import AgentRegistry, AgentTaskResult, MultiAgentSupervisor
from ..config import AppConfig
from ..core.budget import BudgetExceeded, BudgetLimits, BudgetTracker
from ..core.models import Message
from ..observability import RunRecorder
from ..providers import ProviderManager
from ..storage import AgentTaskStore, RunStore, SessionStore
from ..tools import ApprovalHandler
from .turn import TurnExecutor, TurnResult
from .turn_models import BudgetScope, RunLineage, TurnHooks, TurnOptions, TurnRequest


@dataclass(frozen=True, slots=True)
class MultiAgentDependencies:
    config: AppConfig
    sessions: SessionStore
    runs: RunStore
    tasks: AgentTaskStore
    agents: AgentRegistry
    models: ProviderManager
    turns: TurnExecutor


@dataclass(frozen=True, slots=True)
class MultiAgentRequest:
    message: str
    session_id: str | None
    supervisor: str
    workers: tuple[str, ...] | None = None
    provider: str | None = None
    model: str | None = None
    interaction_source: str = "application"
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class MultiAgentHooks:
    stream_handler: object | None = None
    event_listener: object | None = None
    approval_handler: ApprovalHandler | None = None


class MultiAgentExecutor:
    """Execute one multi-Agent request with dependencies fixed at construction."""

    def __init__(self, dependencies: MultiAgentDependencies) -> None:
        self.dependencies = dependencies

    async def execute(
        self,
        request: MultiAgentRequest,
        *,
        hooks: MultiAgentHooks | None = None,
    ) -> TurnResult:
        return await _execute_multi_run(
            self.dependencies,
            request,
            hooks or MultiAgentHooks(),
        )


async def _execute_multi_run(
    dependencies: MultiAgentDependencies,
    request: MultiAgentRequest,
    hooks: MultiAgentHooks,
) -> TurnResult:
    config = dependencies.config
    sessions = dependencies.sessions
    runs = dependencies.runs
    task_store = dependencies.tasks
    agent_registry = dependencies.agents
    turn_executor = dependencies.turns
    message = request.message

    supervisor_spec = agent_registry.get(request.supervisor)
    workers = list(request.workers) if request.workers else [
        name
        for name in agent_registry.worker_names()
        if name not in {config.default_agent, request.supervisor}
    ]
    if not workers:
        raise SystemExit("没有可用 Worker，请在 config.toml 中定义或传入 --worker")
    for name in workers:
        agent_registry.get(name)

    session_id = sessions.ensure(request.session_id, title=f"multi: {message[:72]}")
    provider = dependencies.models.get(
        request.provider or supervisor_spec.provider,
        model=(
            request.model
            or (
                supervisor_spec.model
                if request.provider in {None, supervisor_spec.provider}
                else None
            )
        ),
    )
    root_run_id = runs.start(
        session_id,
        provider.name,
        provider.model,
        agent_name=supervisor_spec.name,
        request_id=request.request_id,
    )
    recorder = RunRecorder(
        session_id,
        root_run_id,
        sessions,
        runs,
        config.workspace / "logs",
        request_id=request.request_id,
        provider=provider.name,
        model=provider.model,
        source=request.interaction_source,
        agent_name=supervisor_spec.name,
        event_listener=hooks.event_listener,
    )
    recorder.emit(
        "run.started",
        {
            "provider": provider.name,
            "model": provider.model,
            "agent": supervisor_spec.name,
            "root_run_id": root_run_id,
            "mode": "multi_agent",
            "request_id": request.request_id,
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
        worker_provider = dependencies.models.get(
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
                request_id=request.request_id,
                query=task.objective,
                history=None,
                agent_spec=worker_spec,
                provider=worker_provider,
                interaction_source="multi_agent_worker",
            ),
            hooks=TurnHooks(
                event_listener=hooks.event_listener,
                approval_handler=hooks.approval_handler,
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
        stream_handler=hooks.stream_handler,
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
