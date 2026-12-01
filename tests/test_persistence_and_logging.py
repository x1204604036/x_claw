import json
import tempfile
import unittest
from pathlib import Path

from x_claw.core.models import Message, ModelResponse, ToolCall
from x_claw.core.react import ReActAgent
from x_claw.observability import RunRecorder
from x_claw.observability.model_calls import ModelRequestSnapshot
from x_claw.providers.errors import ProviderRateLimitError
from x_claw.providers.fake import FakeProvider
from x_claw.providers.retry import RetryingProvider
from x_claw.storage import Database, RunStore, SessionStore
from x_claw.tools import CalculatorTool, ToolRegistry


class PersistenceAndLoggingTest(unittest.IsolatedAsyncioTestCase):
    async def test_session_fork_copies_history_without_reusing_run_ids(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Database(Path(temp_dir) / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            source_id = sessions.create(title="source")
            run_id = runs.start(source_id, "fake", "model")
            sessions.append_message(
                source_id,
                Message(role="user", content="first"),
                run_id=run_id,
                step=1,
            )
            sessions.append_message(
                source_id,
                Message(role="assistant", content="answer"),
                run_id=run_id,
                step=1,
            )

            runs.finish(run_id, status='completed')
            fork_id = sessions.fork(source_id, title="forked")
            fork_rows = sessions.message_rows(fork_id)

            self.assertNotEqual(fork_id, source_id)
            self.assertEqual([row["content"] for row in fork_rows], ["first", "answer"])
            self.assertTrue(all(row["run_id"] is None for row in fork_rows))

    async def test_running_runs_are_marked_interrupted_on_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Database(Path(temp_dir) / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            session_id = sessions.create()
            run_id = runs.start(session_id, "fake", "model")

            recovered = runs.recover_interrupted()

            self.assertEqual(recovered, [run_id])
            self.assertEqual(runs.get(run_id)["status"], "interrupted")
            self.assertEqual(
                runs.events(run_id)[-1]["event_type"],
                "run.interrupted",
            )

    async def test_finish_if_running_does_not_overwrite_terminal_status(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Database(Path(temp_dir) / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            session_id = sessions.create()
            run_id = runs.start(session_id, "fake", "model")

            self.assertTrue(
                runs.finish_if_running(run_id, status="failed", error="prepare_failed")
            )
            self.assertFalse(
                runs.finish_if_running(run_id, status="cancelled", error="late_cleanup")
            )
            self.assertEqual(runs.get(run_id)["status"], "failed")
            self.assertEqual(runs.get(run_id)["error"], "prepare_failed")

    async def test_model_request_snapshot_is_immutable_and_keeps_one_message_copy(self) -> None:
        messages = [
            Message(role="system", content="system prompt"),
            Message(role="user", content="original query"),
        ]
        tools = [{"name": "calculator", "input_schema": {"type": "object"}}]

        snapshot = ModelRequestSnapshot.capture(
            provider="fake",
            model="scripted-fake",
            messages=messages,
            tools=tools,
            stage="agent_loop",
            step=1,
            model_call_id="call-a",
            captured_at="2026-08-30T10:00:00.000+08:00",
            prompt_sections=[{"name": "base_system", "chars": 13}],
        )
        messages[-1].content = "mutated query"
        tools[0]["name"] = "mutated-tool"

        payload = snapshot.to_log_payload()
        self.assertEqual(payload["model_call_id"], "call-a")
        self.assertEqual(payload["messages"][-1]["content"], "original query")
        self.assertEqual(payload["tool_schemas"][0]["name"], "calculator")
        self.assertEqual(snapshot.system_prompt, "system prompt")
        self.assertEqual(
            payload["prompt_sections"],
            [{"name": "base_system", "chars": 13}],
        )
        self.assertNotIn("system_prompt", payload)

    async def test_session_service_has_explicit_create_exists_and_history_api(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database = Database(Path(temp_dir) / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)

            session_id = sessions.create(title="显式会话")

            self.assertTrue(sessions.exists(session_id))
            self.assertEqual(sessions.get_history(session_id), [])
            self.assertFalse(sessions.exists("missing-session"))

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

            answer, _ = await ReActAgent(provider, tools).run(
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
            session_events = runs.events_for_session(session_id)
            self.assertEqual(
                [event["id"] for event in session_events],
                [event["id"] for event in events],
            )
            event_types = [event["event_type"] for event in events]
            self.assertTrue(all(event["created_at"].endswith("+08:00") for event in events))
            self.assertEqual(event_types[0], "run.started")
            self.assertIn("turn.started", event_types)
            self.assertEqual(event_types.count("step.started"), 2)
            self.assertEqual(event_types.count("step.ended"), 2)
            self.assertIn("turn.ended", event_types)
            self.assertIn("query.received", event_types)
            self.assertIn("model.requested", event_types)
            self.assertIn("tool.started", event_types)
            self.assertIn("tool.completed", event_types)
            self.assertIn("reasoning.summary", event_types)
            self.assertIn("query.completed", event_types)
            self.assertEqual(event_types[-1], "run.completed")
            turn_started = next(
                event for event in events if event["event_type"] == "turn.started"
            )
            turn_ended = next(
                event for event in events if event["event_type"] == "turn.ended"
            )
            self.assertEqual(turn_started["payload"]["status"], "running")
            self.assertEqual(turn_ended["payload"]["status"], "completed")

            system_lines = recorder.system_log_path.read_text(
                encoding="utf-8"
            ).splitlines()
            system_events = [json.loads(line) for line in system_lines]
            self.assertLessEqual(len(system_events), len(events))
            self.assertTrue(all(event["category"] == "system" for event in system_events))
            self.assertTrue(all(event["timestamp"] for event in system_events))
            self.assertTrue(
                all(event["timestamp"].endswith("+08:00") for event in system_events)
            )
            self.assertTrue(all(event["code_file"] for event in system_events))
            self.assertTrue(all(event["code_function"] for event in system_events))
            self.assertTrue(
                all(isinstance(event["code_line"], int) for event in system_events)
            )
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
            self.assertEqual(len({event["model_call_id"] for event in model_calls}), 2)
            self.assertTrue(all(event["snapshot_captured_at"] for event in model_calls))
            requested_call_ids = {
                event["payload"]["model_call_id"]
                for event in events
                if event["event_type"] == "model.requested"
            }
            self.assertEqual(
                requested_call_ids,
                {event["model_call_id"] for event in model_calls},
            )
            self.assertTrue(
                all(event["category"] == "model_call" for event in model_calls)
            )
            self.assertEqual(model_calls[0]["session_id"], session_id)
            self.assertTrue(
                all(event["timestamp"].endswith("+08:00") for event in model_calls)
            )
            self.assertTrue(
                all(
                    event["code_file"] == "src/x_claw/core/model_invoker.py"
                    for event in model_calls
                )
            )
            self.assertTrue(
                all(event["code_function"] == "_record_model_call" for event in model_calls)
            )
            self.assertTrue(
                all(isinstance(event["code_line"], int) for event in model_calls)
            )
            self.assertEqual(
                model_calls[0]["messages"][-1]["content"],
                "计算 6 * 7，password=***REDACTED***",
            )
            self.assertNotIn("input", model_calls[0])
            self.assertNotIn("context", model_calls[0])
            for logged, requested in zip(model_calls, provider.requests, strict=True):
                self.assertEqual(logged["message_count"], len(requested))
                self.assertEqual(
                    [item["role"] for item in logged["messages"]],
                    [message.role for message in requested],
                )
            self.assertEqual(model_calls[-1]["output"]["content"], "42")
            self.assertTrue(all(event["attempt_count"] == 1 for event in model_calls))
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

    async def test_retry_is_one_snapshot_with_an_explicit_attempt_count(self) -> None:
        class FlakyProvider:
            name = "flaky"
            model = "retry-model"

            def __init__(self) -> None:
                self.calls = 0

            async def generate(self, messages, tools):
                self.calls += 1
                if self.calls == 1:
                    raise ProviderRateLimitError("slow down", retryable=True)
                return ModelResponse(Message(role="assistant", content="ok"))

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = Database(root / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            session_id = sessions.ensure("retry-session")
            run_id = runs.start(session_id, "flaky", "retry-model")
            recorder = RunRecorder(
                session_id,
                run_id,
                sessions,
                runs,
                root / "logs",
                provider="flaky",
                model="retry-model",
            )
            inner = FlakyProvider()
            provider = RetryingProvider(inner, max_retries=1, base_delay_seconds=0)

            answer, _ = await ReActAgent(provider, ToolRegistry()).run(
                "retry once",
                observer=recorder,
            )

            model_calls = [
                json.loads(line)
                for line in recorder.model_log_path.read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(answer, "ok")
            self.assertEqual(inner.calls, 2)
            self.assertEqual(len(model_calls), 1)
            self.assertEqual(model_calls[0]["attempt_count"], 2)
            self.assertEqual(model_calls[0]["retry_count"], 1)
            self.assertEqual(model_calls[0]["messages"][-1]["content"], "retry once")


if __name__ == "__main__":
    unittest.main()
