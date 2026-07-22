import json
import tempfile
import unittest
from pathlib import Path

from x_claw.cli import _execute_turn
from x_claw.config import AppConfig
from x_claw.core.models import Message, ModelResponse, ToolCall
from x_claw.providers.fake import FakeProvider
from x_claw.storage import Database, RunStore, SessionStore


class ToolRuntimeIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_read_file_flows_through_policy_validation_and_logging(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "README.md").write_text("# Demo\n", encoding="utf-8")
            config = AppConfig(workspace=root / "state", tool_workspace=root)
            database = Database(config.workspace / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            session_id = sessions.ensure("tool-flow")
            provider = FakeProvider(
                [
                    ModelResponse(
                        Message(
                            role="assistant",
                            tool_calls=[
                                ToolCall("read-1", "read_file", {"path": "README.md"})
                            ],
                        )
                    ),
                    ModelResponse(Message(role="assistant", content="项目名是 Demo。")),
                ]
            )

            result = await _execute_turn(
                config,
                sessions,
                runs,
                provider,
                session_id,
                "读取 README",
            )

            self.assertEqual(result.answer, "项目名是 Demo。")
            tool_message = next(
                message for message in provider.requests[1] if message.role == "tool"
            )
            self.assertIn("# Demo", tool_message.content or "")
            event_types = [event["event_type"] for event in runs.events(result.run_id)]
            self.assertIn("tool.policy.checked", event_types)
            self.assertIn("tool.arguments.validated", event_types)
            self.assertIn("tool.execution.started", event_types)
            self.assertIn("tool.execution.completed", event_types)

    async def test_noninteractive_ask_tool_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = AppConfig(workspace=root / "state", tool_workspace=root)
            database = Database(config.workspace / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            session_id = sessions.ensure("ask-flow")
            provider = FakeProvider(
                [
                    ModelResponse(
                        Message(
                            role="assistant",
                            tool_calls=[
                                ToolCall(
                                    "write-1",
                                    "write_file",
                                    {"path": "blocked.txt", "content": "no"},
                                )
                            ],
                        )
                    ),
                    ModelResponse(Message(role="assistant", content="写入未获批准。")),
                ]
            )

            result = await _execute_turn(
                config,
                sessions,
                runs,
                provider,
                session_id,
                "写文件",
            )

            self.assertFalse((root / "blocked.txt").exists())
            tool_message = next(
                message for message in provider.requests[1] if message.role == "tool"
            )
            payload = json.loads(tool_message.content or "{}")
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"], "ToolApprovalDenied")
            event_types = [event["event_type"] for event in runs.events(result.run_id)]
            self.assertIn("tool.approval.requested", event_types)
            self.assertIn("tool.approval.denied", event_types)


if __name__ == "__main__":
    unittest.main()

