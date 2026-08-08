from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace

from ..core.budget import BudgetExceeded, BudgetLimits, BudgetTracker
from ..core.models import Message
from ..core.protocols import LLMProvider
from ..core.streaming import StreamHandler, generate_with_stream
from ..observability.recorder import RunRecorder
from ..storage.tasks import AgentTaskStore
from .registry import AgentRegistry
from .tasks import AgentTask, AgentTaskResult

WorkerRunner = Callable[
    [AgentTask, BudgetLimits, BudgetTracker],
    Awaitable[AgentTaskResult],
]


@dataclass(frozen=True, slots=True)
class MultiAgentResult:
    answer: str
    tasks: tuple[AgentTask, ...]
    results: tuple[AgentTaskResult, ...]


class MultiAgentSupervisor:
    def __init__(
        self,
        provider: LLMProvider,
        registry: AgentRegistry,
        task_store: AgentTaskStore,
        recorder: RunRecorder,
        *,
        root_run_id: str,
        worker_names: Sequence[str],
        worker_runner: WorkerRunner,
        max_tasks: int = 3,
        max_concurrency: int = 3,
        worker_timeout_seconds: float = 180.0,
        stream_handler: StreamHandler | None = None,
        budget_limits: BudgetLimits | None = None,
    ) -> None:
        self.provider = provider
        self.registry = registry
        self.task_store = task_store
        self.recorder = recorder
        self.root_run_id = root_run_id
        self.worker_names = tuple(dict.fromkeys(worker_names))
        self.worker_runner = worker_runner
        self.max_tasks = max(1, max_tasks)
        self.max_concurrency = max(1, max_concurrency)
        self.worker_timeout_seconds = worker_timeout_seconds
        self.stream_handler = stream_handler
        self.budget_limits = budget_limits or BudgetLimits()
        self.budget = BudgetTracker(self.budget_limits)
        for name in self.worker_names:
            self.registry.get(name)

    async def run(self, objective: str) -> MultiAgentResult:
        self.recorder.emit(
            "multi_agent.budget.prepared",
            {
                "max_duration_seconds": self.budget_limits.max_duration_seconds,
                "max_model_requests": self.budget_limits.max_model_requests,
                "max_tool_calls": self.budget_limits.max_tool_calls,
                "max_total_tokens": self.budget_limits.max_total_tokens,
                "max_estimated_cost_usd": self.budget_limits.max_estimated_cost_usd,
            },
        )
        self._set_phase("planning")
        self.recorder.emit(
            "agent.delegation.started",
            {"objective": objective, "workers": self.worker_names},
        )
        tasks = await self._plan(objective)
        self._set_phase("delegating")
        worker_limits = self._allocate_worker_limits(tasks)
        for task in tasks:
            self.task_store.create(task, self.root_run_id, self.root_run_id)
            self.recorder.emit(
                "agent.task.created",
                {
                    "task_id": task.id,
                    "assigned_agent": task.assigned_agent,
                    "objective": task.objective,
                    "expected_output": task.expected_output,
                },
            )

        self._set_phase("worker_running")
        semaphore = asyncio.Semaphore(self.max_concurrency)
        results_by_id: dict[str, AgentTaskResult] = {}

        async def run_one(task: AgentTask) -> None:
            worker_started_at = time.monotonic()
            limits = worker_limits.get(task.id)
            try:
                async with semaphore:
                    self.task_store.start(task.id)
                    self.recorder.emit(
                        "agent.task.started",
                        {
                            "task_id": task.id,
                            "assigned_agent": task.assigned_agent,
                            "budget": (
                                {
                                    "max_model_requests": limits.max_model_requests,
                                    "max_tool_calls": limits.max_tool_calls,
                                    "max_total_tokens": limits.max_total_tokens,
                                    "max_estimated_cost_usd": (
                                        limits.max_estimated_cost_usd
                                    ),
                                }
                                if limits is not None
                                else None
                            ),
                        },
                    )
                    if limits is None:
                        raise BudgetExceeded("worker_quota", 1, 0)
                    async with asyncio.timeout(self.worker_timeout_seconds):
                        result = await self.worker_runner(task, limits, self.budget)
            except TimeoutError:
                result = AgentTaskResult(
                    task_id=task.id,
                    assigned_agent=task.assigned_agent,
                    status="timed_out",
                    summary="",
                    error=f"Worker 超过 {self.worker_timeout_seconds} 秒",
                )
            except asyncio.CancelledError:
                cancelled = AgentTaskResult(
                    task_id=task.id,
                    assigned_agent=task.assigned_agent,
                    status="cancelled",
                    summary="",
                    error="父任务取消",
                )
                child_run = self.recorder.run_store.for_task(task.id)
                if child_run:
                    cancelled = replace(
                        cancelled,
                        child_run_id=child_run["id"],
                    )
                self.task_store.finish(cancelled)
                self.recorder.emit(
                    "agent.worker.cancelled",
                    {"task_id": task.id, "assigned_agent": task.assigned_agent},
                )
                raise
            except BudgetExceeded as exc:
                result = AgentTaskResult(
                    task_id=task.id,
                    assigned_agent=task.assigned_agent,
                    status="budget_exceeded",
                    summary="",
                    error=str(exc),
                )
            except Exception as exc:
                result = AgentTaskResult(
                    task_id=task.id,
                    assigned_agent=task.assigned_agent,
                    status="failed",
                    summary="",
                    error=f"{type(exc).__name__}: {exc}",
                )
            child_run = self.recorder.run_store.for_task(task.id)
            if child_run and result.child_run_id is None:
                result = replace(result, child_run_id=child_run["id"])
            self.task_store.finish(result)
            results_by_id[task.id] = result
            event = (
                "agent.task.completed"
                if result.status == "completed"
                else "agent.task.failed"
            )
            self.recorder.emit(
                event,
                {
                    "task_id": task.id,
                    "assigned_agent": task.assigned_agent,
                    "status": result.status,
                    "child_run_id": result.child_run_id,
                    "error": result.error,
                    "duration_ms": _elapsed_ms(worker_started_at),
                },
            )

        async with asyncio.TaskGroup() as group:
            for task in tasks:
                group.create_task(run_one(task), name=f"worker:{task.assigned_agent}:{task.id}")

        results = tuple(results_by_id[task.id] for task in tasks)
        self.recorder.emit(
            "agent.delegation.completed",
            {
                "task_count": len(tasks),
                "completed": sum(item.status == "completed" for item in results),
                "failed": sum(item.status != "completed" for item in results),
            },
        )
        self._set_phase("synthesizing")
        answer = await self._synthesize(objective, results)
        return MultiAgentResult(answer=answer, tasks=tuple(tasks), results=results)

    async def _plan(self, objective: str) -> list[AgentTask]:
        worker_descriptions = [
            {
                "name": name,
                "description": self.registry.get(name).description,
            }
            for name in self.worker_names
        ]
        self.recorder.emit(
            "agent.planning.started",
            {"objective": objective, "workers": worker_descriptions},
        )
        prompt = (
            "把用户任务拆成最多 "
            f"{self.max_tasks} 个可并行子任务。只能从给定 workers 中选择。"
            "只输出 JSON：{\"tasks\":[{\"agent\":\"name\","
            "\"objective\":\"...\",\"expected_output\":\"...\"}]}。\n"
            f"workers={json.dumps(worker_descriptions, ensure_ascii=False)}\n"
            f"用户任务={objective}"
        )
        planning_messages = [
            Message(role="system", content="你是多 Agent 任务规划器。"),
            Message(role="user", content=prompt),
        ]
        model_started_at = time.monotonic()
        model_invoked = False
        model_call_recorded = False
        try:
            self._budget_before_model("planning")
            model_invoked = True
            response = await self.provider.generate(planning_messages, [])
            self.recorder.record_model_call(
                planning_messages,
                [],
                status="completed",
                stage="supervisor.planning",
                response=response,
                duration_ms=_elapsed_ms(model_started_at),
            )
            model_call_recorded = True
            self._budget_after_model("planning", response)
        except BudgetExceeded:
            raise
        except asyncio.CancelledError:
            if model_invoked and not model_call_recorded:
                self.recorder.record_model_call(
                    planning_messages,
                    [],
                    status="cancelled",
                    stage="supervisor.planning",
                    error={"error": "CancelledError", "message": "模型调用已取消"},
                    duration_ms=_elapsed_ms(model_started_at),
                )
            raise
        except Exception as exc:
            failure = _model_failure_metrics(exc, model_started_at)
            if model_invoked and not model_call_recorded:
                self.recorder.record_model_call(
                    planning_messages,
                    [],
                    status="failed",
                    stage="supervisor.planning",
                    error=failure,
                    duration_ms=failure["duration_ms"],
                )
            self.recorder.emit(
                "agent.planning.model.failed",
                failure,
            )
            self.recorder.emit(
                "agent.planning.fallback",
                {"reason": "model_failed", "error": type(exc).__name__},
            )
            tasks = self._fallback_plan(objective)
        else:
            self.recorder.emit(
                "agent.planning.model.responded",
                _model_metrics(response, model_started_at, self.provider),
            )
            try:
                tasks = self._parse_plan(response.message.content or "")
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                self.recorder.emit(
                    "agent.planning.fallback",
                    {
                        "reason": "invalid_plan",
                        "error": type(exc).__name__,
                        "message": str(exc),
                    },
                )
                tasks = self._fallback_plan(objective)
        self.recorder.emit(
            "agent.planning.completed",
            {
                "tasks": [
                    {"task_id": task.id, "agent": task.assigned_agent, "objective": task.objective}
                    for task in tasks
                ]
            },
        )
        return tasks

    def _parse_plan(self, content: str) -> list[AgentTask]:
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
        data = json.loads(cleaned)
        raw_tasks = data.get("tasks") if isinstance(data, dict) else None
        if not isinstance(raw_tasks, list) or not raw_tasks:
            raise ValueError("Supervisor 未返回非空 tasks 数组")
        tasks = []
        for raw in raw_tasks[: self.max_tasks]:
            if not isinstance(raw, dict):
                raise ValueError("Task 必须是对象")
            agent = raw.get("agent")
            objective = raw.get("objective")
            if agent not in self.worker_names:
                raise ValueError(f"Supervisor 选择了未授权 Worker: {agent}")
            if not isinstance(objective, str) or not objective.strip():
                raise ValueError("Task objective 不能为空")
            tasks.append(
                AgentTask(
                    id=uuid.uuid4().hex,
                    objective=objective.strip(),
                    assigned_agent=agent,
                    expected_output=str(raw.get("expected_output") or "给出结论和证据"),
                )
            )
        return tasks

    def _fallback_plan(self, objective: str) -> list[AgentTask]:
        if not self.worker_names:
            raise ValueError("没有可用 Worker")
        return [
            AgentTask(
                id=uuid.uuid4().hex,
                objective=f"从 {name} 的职责角度分析：{objective}",
                assigned_agent=name,
            )
            for name in self.worker_names[: self.max_tasks]
        ]

    async def _synthesize(
        self,
        objective: str,
        results: Sequence[AgentTaskResult],
    ) -> str:
        self.recorder.emit(
            "agent.synthesis.started",
            {"objective": objective, "result_count": len(results)},
        )
        payload = [
            {
                "agent": item.assigned_agent,
                "status": item.status,
                "summary": item.summary,
                "evidence": item.evidence,
                "error": item.error,
                "child_run_id": item.child_run_id,
            }
            for item in results
        ]
        stream_started_at = time.monotonic()
        first_chunk_at: float | None = None
        chunk_count = 0
        output_chars = 0
        streamed_parts: list[str] = []

        async def handle_delta(delta: str) -> None:
            nonlocal first_chunk_at, chunk_count, output_chars
            if first_chunk_at is None:
                first_chunk_at = time.monotonic()
            chunk_count += 1
            output_chars += len(delta)
            streamed_parts.append(delta)
            if self.stream_handler is not None:
                await self.stream_handler(delta)

        synthesis_messages = [
            Message(
                role="system",
                content="你是 Supervisor。基于 Worker 结果回答原始任务，保留证据并标记失败。",
            ),
            Message(
                role="user",
                content=(
                    f"原始任务：{objective}\n"
                    f"Worker 结果：{json.dumps(payload, ensure_ascii=False)}"
                ),
            ),
        ]
        model_invoked = False
        model_call_recorded = False
        try:
            model_started_at = time.monotonic()
            self._budget_before_model("synthesis")
            if self.stream_handler is not None:
                self.recorder.emit(
                    "agent.synthesis.stream.started",
                    {"provider": self.provider.name, "model": self.provider.model},
                )
            model_invoked = True
            response = await generate_with_stream(
                self.provider,
                synthesis_messages,
                [],
                handle_delta if self.stream_handler is not None else None,
            )
            self.recorder.record_model_call(
                synthesis_messages,
                [],
                status="completed",
                stage="supervisor.synthesis",
                response=response,
                duration_ms=_elapsed_ms(model_started_at),
                time_to_first_token_ms=_first_token_ms(
                    model_started_at,
                    first_chunk_at,
                ),
                chunk_count=chunk_count,
            )
            model_call_recorded = True
            self._budget_after_model("synthesis", response)
            if self.stream_handler is not None:
                self.recorder.emit(
                    "agent.synthesis.stream.completed",
                    {
                        "chunk_count": chunk_count,
                        "output_chars": output_chars,
                        "time_to_first_token_ms": _first_token_ms(
                            stream_started_at,
                            first_chunk_at,
                        ),
                        "stream_duration_ms": _elapsed_ms(stream_started_at),
                    },
                )
            self.recorder.emit(
                "agent.synthesis.model.responded",
                _model_metrics(response, model_started_at, self.provider),
            )
            answer = response.message.content or self._fallback_synthesis(results)
        except BudgetExceeded as exc:
            self.recorder.emit(
                "agent.synthesis.fallback",
                {
                    "reason": "budget_exceeded",
                    "dimension": exc.dimension,
                    "message": str(exc),
                },
            )
            answer = self._fallback_synthesis(results)
        except asyncio.CancelledError:
            if model_invoked and not model_call_recorded:
                self.recorder.record_model_call(
                    synthesis_messages,
                    [],
                    status="cancelled",
                    stage="supervisor.synthesis",
                    error={"error": "CancelledError", "message": "模型调用已取消"},
                    duration_ms=_elapsed_ms(model_started_at),
                    time_to_first_token_ms=_first_token_ms(
                        model_started_at,
                        first_chunk_at,
                    ),
                    chunk_count=chunk_count,
                    partial_output="".join(streamed_parts),
                )
            if self.stream_handler is not None:
                self.recorder.emit(
                    "agent.synthesis.stream.cancelled",
                    {
                        "cancelled_at": "agent_synthesis",
                        "chunk_count": chunk_count,
                        "output_chars": output_chars,
                        "time_to_first_token_ms": _first_token_ms(
                            stream_started_at,
                            first_chunk_at,
                        ),
                        "stream_duration_ms": _elapsed_ms(stream_started_at),
                    },
                )
            raise
        except Exception as exc:
            failure = _model_failure_metrics(exc, model_started_at)
            if model_invoked and not model_call_recorded:
                self.recorder.record_model_call(
                    synthesis_messages,
                    [],
                    status="failed",
                    stage="supervisor.synthesis",
                    error=failure,
                    duration_ms=failure["duration_ms"],
                    time_to_first_token_ms=_first_token_ms(
                        model_started_at,
                        first_chunk_at,
                    ),
                    chunk_count=chunk_count,
                    partial_output="".join(streamed_parts),
                )
            self.recorder.emit(
                "agent.synthesis.failed",
                failure,
            )
            answer = self._fallback_synthesis(results)
        self.recorder.emit(
            "agent.synthesis.completed",
            {"result": answer},
        )
        return answer

    def _set_phase(self, phase: str) -> None:
        self.recorder.run_store.set_phase(self.root_run_id, phase)
        self.recorder.emit("agent.phase.changed", {"phase": phase})

    def _budget_before_model(self, stage: str) -> None:
        try:
            self.budget.before_model()
        except BudgetExceeded as exc:
            self._emit_budget_exceeded(stage, exc)
            raise

    def _budget_after_model(self, stage: str, response) -> None:
        try:
            self.budget.after_model(response.usage)
        except BudgetExceeded as exc:
            self._emit_budget_exceeded(stage, exc)
            raise
        self.recorder.emit(
            "multi_agent.budget.usage",
            {"stage": stage, **self.budget.snapshot()},
        )

    def _emit_budget_exceeded(self, stage: str, exc: BudgetExceeded) -> None:
        self.recorder.emit(
            "multi_agent.budget.exceeded",
            {
                "stage": stage,
                "dimension": exc.dimension,
                "limit": exc.limit,
                "actual": exc.actual,
                **self.budget.snapshot(),
            },
        )

    def _allocate_worker_limits(
        self,
        tasks: Sequence[AgentTask],
    ) -> dict[str, BudgetLimits | None]:
        if not tasks:
            return {}
        remaining = self.budget.remaining()
        task_count = len(tasks)
        model_total = max(0, int(remaining["model_requests"]) - 1)
        token_remaining = int(remaining["total_tokens"])
        synthesis_token_reserve = min(2000, max(1, token_remaining // 5))
        token_total = max(0, token_remaining - synthesis_token_reserve)
        tool_total = int(remaining["tool_calls"])
        cost_remaining = float(remaining["estimated_cost_usd"])
        worker_cost_total = (
            cost_remaining * 0.8
            if self.budget_limits.max_estimated_cost_usd > 0
            else 0.0
        )

        model_shares = _integer_shares(model_total, task_count)
        token_shares = _integer_shares(token_total, task_count)
        tool_shares = _integer_shares(tool_total, task_count)
        cost_share = worker_cost_total / task_count if task_count else 0.0
        allocated: dict[str, BudgetLimits | None] = {}
        for index, task in enumerate(tasks):
            if model_shares[index] < 1 or token_shares[index] < 1:
                allocated[task.id] = None
                continue
            allocated[task.id] = BudgetLimits(
                max_duration_seconds=min(
                    self.worker_timeout_seconds,
                    max(0.001, float(remaining["duration_seconds"])),
                ),
                max_model_requests=model_shares[index],
                max_tool_calls=max(1, tool_shares[index]),
                max_total_tokens=token_shares[index],
                max_estimated_cost_usd=cost_share,
            )
        self.recorder.emit(
            "multi_agent.budget.allocated",
            {
                "synthesis_token_reserve": synthesis_token_reserve,
                "workers": [
                    {
                        "task_id": task.id,
                        "assigned_agent": task.assigned_agent,
                        "max_model_requests": (
                            allocated[task.id].max_model_requests
                            if allocated[task.id]
                            else 0
                        ),
                        "max_tool_calls": (
                            allocated[task.id].max_tool_calls
                            if allocated[task.id]
                            else 0
                        ),
                        "max_total_tokens": (
                            allocated[task.id].max_total_tokens
                            if allocated[task.id]
                            else 0
                        ),
                        "max_estimated_cost_usd": (
                            allocated[task.id].max_estimated_cost_usd
                            if allocated[task.id]
                            else 0
                        ),
                    }
                    for task in tasks
                ],
            },
        )
        return allocated

    @staticmethod
    def _fallback_synthesis(results: Sequence[AgentTaskResult]) -> str:
        lines = []
        for result in results:
            if result.status == "completed":
                lines.append(f"[{result.assigned_agent}] {result.summary}")
            else:
                lines.append(f"[{result.assigned_agent}] 失败：{result.error}")
        return "\n\n".join(lines)


def _elapsed_ms(started_at: float) -> float:
    return round((time.monotonic() - started_at) * 1000, 3)


def _first_token_ms(started_at: float, first_chunk_at: float | None) -> float | None:
    if first_chunk_at is None:
        return None
    return round((first_chunk_at - started_at) * 1000, 3)


def _model_metrics(response, started_at: float, provider) -> dict[str, object]:
    return {
        "provider": provider.name,
        "model": provider.model,
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
        "attempts": response.attempts,
        "retry_count": response.retry_count,
        "queue_wait_ms": response.queue_wait_ms,
        "duration_ms": _elapsed_ms(started_at),
    }


def _model_failure_metrics(exc: Exception, started_at: float) -> dict[str, object]:
    attempts = getattr(exc, "attempts", 1)
    return {
        "error": type(exc).__name__,
        "message": str(exc),
        "duration_ms": _elapsed_ms(started_at),
        "attempts": attempts,
        "retry_count": max(attempts - 1, 0),
        "category": getattr(exc, "category", None),
        "retryable": getattr(exc, "retryable", None),
        "status_code": getattr(exc, "status_code", None),
    }


def _integer_shares(total: int, count: int) -> list[int]:
    if count <= 0:
        return []
    base, remainder = divmod(max(0, total), count)
    return [base + (1 if index < remainder else 0) for index in range(count)]
