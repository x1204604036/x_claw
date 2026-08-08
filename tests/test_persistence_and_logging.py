import json
import tempfile
import unittest
from pathlib import Path

from x_claw.core.models import Message, ModelResponse, ToolCall
from x_claw.core.runtime import AgentRuntime
from x_claw.observability import RunRecorder
from x_claw.providers.fake import FakeProvider
from x_claw.storage import Database, RunStore, SessionStore
from x_claw.tools import CalculatorTool, ToolRegistry


class PersistenceAndLoggingTest(unittest.IsolatedAsyncioTestCase):
    async def test_query_flow_is_persisted_and_written_to_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = Database(root / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            session_id = sessions.ensure("session-a", title="demo")
            run_id = runs.start(session_id, "fake", "scripted-fake")
            recorder = RunRecorder(
                session_id,
                run_id,
                sessions,
                runs,
                root / "logs",
                provider="fake",
                model="scripted-fake",
            )
            recorder.emit("run.started", {"provider": "fake", "model": "scripted-fake"})

            provider = FakeProvider(
                [
                    ModelResponse(
                        Message(
                            role="assistant",
                            tool_calls=[
                                ToolCall(
                                    id="call-1",
                                    name="calculator",
                                    arguments={"expression": "6 * 7"},
                                )
                            ],
                        )
                    ),
                    ModelResponse(Message(role="assistant", content="42")),
                ]
            )
            tools = ToolRegistry()
            tools.register(CalculatorTool())

            answer, _ = await AgentRuntime(provider, tools).run(
                "计算 6 * 7，password=top-secret",
                observer=recorder,
            )
            recorder.emit("run.completed", {"result": answer})
            runs.finish(run_id, status="completed")

            self.assertEqual(answer, "42")
            self.assertEqual(len(sessions.get_messages(session_id)), 4)
            run = runs.get(run_id)
            self.assertIsNotNone(run)
            self.assertEqual(run["status"], "completed")

            events = runs.events(run_id)
            event_types = [event["event_type"] for event in events]
            self.assertEqual(event_types[0], "run.started")
            self.assertIn("query.received", event_types)
            self.assertIn("model.requested", event_types)
            self.assertIn("tool.started", event_types)
            self.assertIn("tool.completed", event_types)
            self.assertIn("query.completed", event_types)
            self.assertEqual(event_types[-1], "run.completed")

            system_lines = recorder.system_log_path.read_text(
                encoding="utf-8"
            ).splitlines()
            system_events = [json.loads(line) for line in system_lines]
            self.assertLessEqual(len(system_events), len(events))
            self.assertTrue(all(event["category"] == "system" for event in system_events))
            self.assertTrue(all(event["timestamp"] for event in system_events))
            self.assertTrue(all(event["provider"] == "fake" for event in system_events))
            self.assertTrue(
                all(event["model"] == "scripted-fake" for event in system_events)
            )
            tool_event = next(
                event for event in system_events if event["event"] == "tool.completed"
            )
            self.assertEqual(tool_event["payload"]["result"], 42)
            self.assertFalse(
                any(event["event"] == "model.stream.delta" for event in system_events)
            )

            model_lines = recorder.model_log_path.read_text(
                encoding="utf-8"
            ).splitlines()
            model_calls = [json.loads(line) for line in model_lines]
            self.assertEqual(len(model_calls), 2)
            self.assertTrue(
                all(event["category"] == "model_call" for event in model_calls)
            )
            self.assertEqual(model_calls[0]["session_id"], session_id)
            self.assertEqual(
                model_calls[0]["input"]["content"],
                "计算 6 * 7，password=***REDACTED***",
            )
            self.assertEqual(model_calls[0]["context"][0]["role"], "system")
            self.assertEqual(model_calls[-1]["output"]["content"], "42")
            self.assertIn("estimated_input_tokens", model_calls[0])
            self.assertIn("input_tokens", model_calls[0])
            self.assertIn("output_tokens", model_calls[0])

    async def test_sessions_do_not_share_messages(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Database(Path(temp_dir) / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            sessions.ensure("one")
            sessions.ensure("two")
            sessions.append_message(
                "one",
                Message(role="user", content="只属于 one"),
                run_id=None,
                step=None,
            )

            self.assertEqual(len(sessions.get_messages("one")), 1)
            self.assertEqual(sessions.get_messages("two"), [])


if __name__ == "__main__":
    unittest.main()
