import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path

from x_claw.agents import (
    AgentRegistry,
    AgentSpec,
    AgentTaskResult,
    MultiAgentSupervisor,
)
from x_claw.cli import _execute_turn
from x_claw.config import AppConfig
from x_claw.core.models import Message, ModelResponse
from x_claw.observability import RunRecorder
from x_claw.providers.fake import FakeProvider
from x_claw.storage import AgentTaskStore, Database, RunStore, SessionStore


class MultiAgentSupervisorTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.database = Database(root / "test.db")
        self.database.initialize()
        self.sessions = SessionStore(self.database)
        self.runs = RunStore(self.database)
        self.tasks = AgentTaskStore(self.database)
        self.session_id = self.sessions.ensure("root-session")
        self.root_run_id = self.runs.start(
            self.session_id, "fake", "scripted-fake", agent_name="supervisor"
        )
        self.recorder = RunRecorder(
            self.session_id,
            self.root_run_id,
            self.sessions,
            self.runs,
            root / "logs",
        )
        self.registry = AgentRegistry(
            [
                AgentSpec("supervisor", "调度"),
                AgentSpec("researcher", "研究"),
                AgentSpec("reviewer", "审查"),
            ]
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    async def test_workers_run_in_parallel_and_are_persisted(self) -> None:
        provider = FakeProvider(
            [
                ModelResponse(
                    Message(
                        role="assistant",
                        content=(
                            '{"tasks":['
                            '{"agent":"researcher","objective":"检查实现"},'
                            '{"agent":"reviewer","objective":"检查风险"}'
                            "]}"
                        ),
                    )
                ),
                ModelResponse(Message(role="assistant", content="综合结论")),
            ]
        )
        active = 0
        max_active = 0
        lock = asyncio.Lock()

        async def runner(task):
            nonlocal active, max_active
            async with lock:
                active += 1
                max_active = max(max_active, active)
            await asyncio.sleep(0.02)
            async with lock:
                active -= 1
            return AgentTaskResult(
                task.id, task.assigned_agent, "completed", f"{task.objective} 完成"
            )

        supervisor = MultiAgentSupervisor(
            provider,
            self.registry,
            self.tasks,
            self.recorder,
            root_run_id=self.root_run_id,
            worker_names=["researcher", "reviewer"],
            worker_runner=runner,
            max_concurrency=2,
        )
        result = await supervisor.run("分析项目")

        self.assertEqual(result.answer, "综合结论")
        self.assertEqual(max_active, 2)
        rows = self.tasks.list_for_root(self.root_run_id)
        self.assertEqual([row["status"] for row in rows], ["completed", "completed"])
        event_types = [item["event_type"] for item in self.runs.events(self.root_run_id)]
        self.assertIn("agent.planning.completed", event_types)
        self.assertIn("agent.synthesis.completed", event_types)

    async def test_one_worker_failure_does_not_cancel_siblings(self) -> None:
        provider = FakeProvider(
            [
                ModelResponse(Message(role="assistant", content="not-json")),
                ModelResponse(Message(role="assistant", content="带失败说明的结论")),
            ]
        )

        async def runner(task):
            if task.assigned_agent == "researcher":
                raise RuntimeError("研究失败")
            return AgentTaskResult(
                task.id, task.assigned_agent, "completed", "审查完成"
            )

        supervisor = MultiAgentSupervisor(
            provider,
            self.registry,
            self.tasks,
            self.recorder,
            root_run_id=self.root_run_id,
            worker_names=["researcher", "reviewer"],
            worker_runner=runner,
        )
        result = await supervisor.run("分析项目")

        self.assertEqual(result.answer, "带失败说明的结论")
        self.assertEqual(
            {item.assigned_agent: item.status for item in result.results},
            {"researcher": "failed", "reviewer": "completed"},
        )

    async def test_worker_timeout_is_recorded_and_synthesized(self) -> None:
        provider = FakeProvider(
            [
                ModelResponse(
                    Message(
                        role="assistant",
                        content=(
                            '{"tasks":[{"agent":"researcher",'
                            '"objective":"慢任务"}]}'
                        ),
                    )
                ),
                ModelResponse(Message(role="assistant", content="超时降级结论")),
            ]
        )

        async def runner(task):
            await asyncio.sleep(0.1)
            return AgentTaskResult(task.id, task.assigned_agent, "completed", "too late")

        supervisor = MultiAgentSupervisor(
            provider,
            self.registry,
            self.tasks,
            self.recorder,
            root_run_id=self.root_run_id,
            worker_names=["researcher"],
            worker_runner=runner,
            worker_timeout_seconds=0.01,
        )
        result = await supervisor.run("测试超时")

        self.assertEqual(result.results[0].status, "timed_out")
        self.assertEqual(self.tasks.list_for_root(self.root_run_id)[0]["status"], "timed_out")

    async def test_parent_cancellation_marks_running_and_waiting_tasks(self) -> None:
        provider = FakeProvider(
            [
                ModelResponse(
                    Message(
                        role="assistant",
                        content=(
                            '{"tasks":['
                            '{"agent":"researcher","objective":"长任务"},'
                            '{"agent":"reviewer","objective":"等待任务"}'
                            "]}"
                        ),
                    )
                )
            ]
        )
        started = asyncio.Event()

        async def runner(task):
            started.set()
            await asyncio.Event().wait()

        supervisor = MultiAgentSupervisor(
            provider,
            self.registry,
            self.tasks,
            self.recorder,
            root_run_id=self.root_run_id,
            worker_names=["researcher", "reviewer"],
            worker_runner=runner,
            max_concurrency=1,
        )
        execution = asyncio.create_task(supervisor.run("测试取消"))
        await started.wait()
        execution.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await execution

        rows = self.tasks.list_for_root(self.root_run_id)
        self.assertEqual({row["status"] for row in rows}, {"cancelled"})
        cancelled_events = [
            event
            for event in self.runs.events(self.root_run_id)
            if event["event_type"] == "agent.worker.cancelled"
        ]
        self.assertEqual(len(cancelled_events), 2)


class AgentIsolationTest(unittest.IsolatedAsyncioTestCase):
    async def test_agent_tool_and_skill_allowlists_are_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = AppConfig(workspace=root / "state", tool_workspace=root)
            database = Database(config.workspace / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            session_id = sessions.ensure("isolated-worker")
            provider = FakeProvider(
                [ModelResponse(Message(role="assistant", content="完成"))]
            )
            spec = AgentSpec(
                "readonly",
                "只读",
                system_prompt="只读 Agent",
                tools=("read_file",),
                skills=(),
                memory_scope="none",
            )

            result = await _execute_turn(
                config,
                sessions,
                runs,
                provider,
                session_id,
                "检查项目",
                agent_spec=spec,
            )

            self.assertEqual(
                {schema["name"] for schema in provider.tool_requests[0]},
                {"read_file"},
            )
            self.assertIn("只读 Agent", provider.requests[0][0].content or "")
            run = runs.get(result.run_id)
            self.assertEqual(run["agent_name"], "readonly")
            events = runs.events(result.run_id)
            memory_event = next(
                item for item in events if item["event_type"] == "memory.search.started"
            )
            self.assertFalse(memory_event["payload"]["enabled"])


class DatabaseMigrationTest(unittest.TestCase):
    def test_existing_runs_table_receives_multi_agent_columns(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "legacy.db"
            connection = sqlite3.connect(path)
            try:
                connection.executescript(
                    """
                    CREATE TABLE sessions (
                        id TEXT PRIMARY KEY, title TEXT, created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE TABLE runs (
                        id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL REFERENCES sessions(id),
                        provider TEXT NOT NULL, model TEXT NOT NULL,
                        status TEXT NOT NULL, error TEXT,
                        started_at TEXT NOT NULL, ended_at TEXT
                    );
                    """
                )
            finally:
                connection.close()
            database = Database(path)
            database.initialize()
            with database.connect() as connection:
                columns = {
                    row["name"] for row in connection.execute("PRAGMA table_info(runs)")
                }
                task_table = connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='agent_tasks'"
                ).fetchone()
            self.assertTrue(
                {
                    "parent_run_id",
                    "root_run_id",
                    "task_id",
                    "agent_name",
                    "request_id",
                }
                <= columns
            )
            self.assertIsNotNone(task_table)


if __name__ == "__main__":
    unittest.main()
