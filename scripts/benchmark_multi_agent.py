from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
import time
from pathlib import Path

from x_claw.agents import (
    AgentRegistry,
    AgentSpec,
    AgentTaskResult,
    MultiAgentSupervisor,
)
from x_claw.core.models import Message, ModelResponse
from x_claw.observability import RunRecorder
from x_claw.providers.fake import FakeProvider
from x_claw.storage import AgentTaskStore, Database, RunStore, SessionStore


async def measure(
    *,
    concurrency: int,
    task_count: int,
    worker_delay_seconds: float,
) -> float:
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        database = Database(root / "benchmark.db")
        database.initialize()
        sessions = SessionStore(database)
        runs = RunStore(database)
        task_store = AgentTaskStore(database)
        session_id = sessions.ensure(f"benchmark-{concurrency}")
        root_run_id = runs.start(
            session_id,
            "fake",
            "benchmark",
            agent_name="supervisor",
        )
        recorder = RunRecorder(
            session_id,
            root_run_id,
            sessions,
            runs,
            root / "logs",
        )
        worker_names = [f"worker-{index}" for index in range(task_count)]
        registry = AgentRegistry(
            [AgentSpec("supervisor", "benchmark supervisor")]
            + [AgentSpec(name, f"benchmark worker {name}") for name in worker_names]
        )
        plan = {
            "tasks": [
                {
                    "agent": name,
                    "objective": f"执行固定任务 {index}",
                    "expected_output": "固定结果",
                }
                for index, name in enumerate(worker_names)
            ]
        }
        provider = FakeProvider(
            [
                ModelResponse(
                    Message(role="assistant", content=json.dumps(plan, ensure_ascii=False))
                ),
                ModelResponse(Message(role="assistant", content="benchmark complete")),
            ]
        )

        async def worker_runner(task):
            await asyncio.sleep(worker_delay_seconds)
            return AgentTaskResult(
                task.id,
                task.assigned_agent,
                "completed",
                "fixed result",
            )

        supervisor = MultiAgentSupervisor(
            provider,
            registry,
            task_store,
            recorder,
            root_run_id=root_run_id,
            worker_names=worker_names,
            worker_runner=worker_runner,
            max_tasks=task_count,
            max_concurrency=concurrency,
        )
        started_at = time.perf_counter()
        await supervisor.run("固定多 Agent Benchmark")
        return time.perf_counter() - started_at


async def benchmark(task_count: int, worker_delay_seconds: float) -> dict[str, float]:
    serial = await measure(
        concurrency=1,
        task_count=task_count,
        worker_delay_seconds=worker_delay_seconds,
    )
    parallel = await measure(
        concurrency=task_count,
        task_count=task_count,
        worker_delay_seconds=worker_delay_seconds,
    )
    return {
        "task_count": task_count,
        "worker_delay_seconds": worker_delay_seconds,
        "serial_seconds": round(serial, 4),
        "parallel_seconds": round(parallel, 4),
        "speedup": round(serial / parallel, 3),
        "time_reduction_percent": round((serial - parallel) / serial * 100, 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="x_claw 多 Agent 并发基准")
    parser.add_argument("--tasks", type=int, default=3)
    parser.add_argument("--worker-delay", type=float, default=0.2)
    args = parser.parse_args()
    if args.tasks < 2:
        raise SystemExit("--tasks 必须至少为 2")
    if args.worker_delay <= 0:
        raise SystemExit("--worker-delay 必须大于 0")
    print(
        json.dumps(
            asyncio.run(benchmark(args.tasks, args.worker_delay)),
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
