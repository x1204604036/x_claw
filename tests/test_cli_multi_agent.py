import asyncio
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from x_claw.application import MultiAgentCommand
from x_claw.application.runtime import get_runtime as get_application_runtime
from x_claw.core.budget import BudgetExceeded
from x_claw.core.models import Message, ModelResponse, Usage
from x_claw.providers.fake import FakeProvider
from x_claw.runtime import configure, initialize, reset
from x_claw.storage import AgentTaskStore, Database, RunStore
from x_claw.storage.runtime import get_runtime as get_storage_runtime


class MultiAgentApplicationEndToEndTest(unittest.TestCase):
    def tearDown(self) -> None:
        reset()

    def test_multi_run_command_persists_trace_and_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = root / "config.toml"
            config_path.write_text(
                f"""
default_provider = "fake"
workspace = "{(root / "workspace").as_posix()}"
tool_workspace = "{root.as_posix()}"
worker_timeout_seconds = 2

[agents.supervisor]
provider = "fake"
model = "supervisor-test"

[agents.researcher]
provider = "fake"
model = "researcher-test"

[agents.reviewer]
provider = "fake"
model = "reviewer-test"
""",
                encoding="utf-8",
            )
            providers = {
                "supervisor-test": FakeProvider(
                    [
                        ModelResponse(
                            Message(
                                role="assistant",
                                content=(
                                    '{"tasks":['
                                    '{"agent":"researcher","objective":"分析架构"},'
                                    '{"agent":"reviewer","objective":"分析风险"}'
                                    "]}"
                                ),
                            ),
                            usage=Usage(30, 12),
                        ),
                        ModelResponse(
                            Message(role="assistant", content="最终报告"),
                            usage=Usage(40, 18),
                        ),
                    ]
                ),
                "researcher-test": FakeProvider(
                    [
                        ModelResponse(
                            Message(role="assistant", content="架构结论"),
                            usage=Usage(20, 8),
                        )
                    ]
                ),
                "reviewer-test": FakeProvider(
                    [
                        ModelResponse(
                            Message(role="assistant", content="风险结论"),
                            usage=Usage(22, 9),
                        )
                    ]
                ),
            }

            def provider_factory(config, name=None, *, model=None):
                return providers[model]

            configure(config_path, provider_factory=provider_factory)
            initialize()
            with patch(
                "x_claw.application.multi_agent.execute_turn",
                side_effect=AssertionError("Multi-Agent 不得调用兼容适配器"),
                create=True,
            ):
                result = asyncio.run(
                    get_application_runtime().conversations.multi(
                        MultiAgentCommand(
                            message="检查项目",
                            supervisor="supervisor",
                        ),
                        "request-multi-success",
                    )
                )

            self.assertIn("最终报告", result.answer)
            database = Database(root / "workspace" / "x_claw.db")
            runs = RunStore(database)
            root_run = runs.list(agent_name="supervisor")[0]
            children = runs.children(root_run["id"])
            tasks = AgentTaskStore(database).list_for_root(root_run["id"])
            metrics = runs.metrics(root_run["id"], include_children=True)

            self.assertEqual(root_run["status"], "completed")
            self.assertEqual(root_run["phase"], "completed")
            self.assertEqual(len(children), 2)
            self.assertEqual({row["status"] for row in tasks}, {"completed"})
            self.assertEqual(metrics["model_requests"], 4)
            self.assertEqual(metrics["input_tokens"], 112)
            self.assertEqual(metrics["output_tokens"], 47)
            self.assertEqual(metrics["aggregate_budget"]["model_requests"], 4)
            self.assertEqual(metrics["aggregate_budget"]["total_tokens"], 159)

            listed = get_storage_runtime().runs.list(agent_name="supervisor")
            self.assertEqual(listed[0]["id"], root_run["id"])

    def test_planning_over_root_budget_persists_terminal_status(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = root / "config.toml"
            config_path.write_text(
                f"""
default_provider = "fake"
workspace = "{(root / "workspace").as_posix()}"
max_total_tokens_per_run = 5

[agents.supervisor]
provider = "fake"
model = "supervisor-budget"

[agents.researcher]
provider = "fake"
model = "worker-budget"
""",
                encoding="utf-8",
            )
            supervisor = FakeProvider(
                [
                    ModelResponse(
                        Message(
                            role="assistant",
                            content=(
                                '{"tasks":[{"agent":"researcher",'
                                '"objective":"不会执行"}]}'
                            ),
                        ),
                        usage=Usage(6, 2),
                    )
                ]
            )

            def provider_factory(config, name=None, *, model=None):
                if model == "supervisor-budget":
                    return supervisor
                self.fail("规划超限后不应创建 Worker Provider")

            configure(config_path, provider_factory=provider_factory)
            initialize()
            with self.assertRaises(BudgetExceeded):
                asyncio.run(
                    get_application_runtime().conversations.multi(
                        MultiAgentCommand(
                            message="测试根预算",
                            supervisor="supervisor",
                            workers=("researcher",),
                        ),
                        "request-multi-budget",
                    )
                )

            database = Database(root / "workspace" / "x_claw.db")
            run = RunStore(database).list(agent_name="supervisor")[0]
            self.assertEqual(run["status"], "budget_exceeded")
            self.assertEqual(run["phase"], "budget_exceeded")


if __name__ == "__main__":
    unittest.main()
