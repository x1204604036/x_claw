import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from x_claw.cli import main
from x_claw.core.models import Message, ModelResponse, Usage
from x_claw.providers.fake import FakeProvider
from x_claw.storage import AgentTaskStore, Database, RunStore


class MultiAgentCliEndToEndTest(unittest.TestCase):
    def test_multi_run_command_persists_trace_and_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = root / "config.toml"
            config_path.write_text(
                f"""
default_provider = "qwen"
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

            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                main(
                    [
                        "--config",
                        str(config_path),
                        "multi-run",
                        "检查项目",
                    ],
                    provider_factory=provider_factory,
                )

            self.assertIn("最终报告", stdout.getvalue())
            database = Database(root / "workspace" / "x_claw.db")
            runs = RunStore(database)
            root_run = runs.list(agent_name="supervisor")[0]
            children = runs.children(root_run["id"])
            tasks = AgentTaskStore(database).list_for_root(root_run["id"])
            metrics = runs.metrics(root_run["id"], include_children=True)

            self.assertEqual(root_run["status"], "completed")
            self.assertEqual(len(children), 2)
            self.assertEqual({row["status"] for row in tasks}, {"completed"})
            self.assertEqual(metrics["model_requests"], 4)
            self.assertEqual(metrics["input_tokens"], 112)
            self.assertEqual(metrics["output_tokens"], 47)

            listed = io.StringIO()
            with contextlib.redirect_stdout(listed):
                main(
                    [
                        "--config",
                        str(config_path),
                        "run",
                        "list",
                        "--agent",
                        "supervisor",
                    ],
                    provider_factory=provider_factory,
                )
            self.assertIn(root_run["id"], listed.getvalue())
            self.assertIn('"model_requests": 4', listed.getvalue())


if __name__ == "__main__":
    unittest.main()
