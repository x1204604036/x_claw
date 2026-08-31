import json
import tempfile
import time
import unittest
from pathlib import Path

from x_claw.agents.hooks import AgentLoopHooks
from x_claw.core.budget import BudgetLimits, BudgetTracker
from x_claw.core.events import NullObserver
from x_claw.core.models import ToolCall
from x_claw.core.tool_dispatcher import ToolCallDispatcher, ToolDispatchRequest
from x_claw.tools import CalculatorTool, ToolContext, ToolExecutor, ToolPolicy, ToolRegistry


class ToolCallDispatcherTest(unittest.IsolatedAsyncioTestCase):
    async def test_success_and_failure_become_ordered_tool_messages(self) -> None:
        class RecordingHooks(AgentLoopHooks):
            def __init__(self) -> None:
                self.results = []

            async def after_tool_call(self, context) -> None:
                self.results.append((context.tool_call.id, context.success))

        class RecordingObserver(NullObserver):
            def __init__(self) -> None:
                self.events = []
                self.messages = []

            def emit(self, event_type, payload, *, step=None) -> None:
                self.events.append((str(event_type), payload, step))

            def emit_event(self, event) -> None:
                self.events.append((event.event_type.value, event.payload, event.step))

            def record_message(self, message, *, step=None) -> None:
                self.messages.append((message, step))

        with tempfile.TemporaryDirectory() as temporary:
            registry = ToolRegistry()
            registry.register(CalculatorTool())
            executor = ToolExecutor(
                registry,
                ToolPolicy({"calculator": "allow"}),
                ToolContext(
                    session_id="session",
                    run_id="run",
                    workspace=Path(temporary),
                    artifact_dir=Path(temporary) / "artifacts",
                ),
            )
            hooks = RecordingHooks()
            observer = RecordingObserver()
            dispatcher = ToolCallDispatcher(executor, hooks=hooks)
            started_at = time.monotonic()

            messages = await dispatcher.dispatch(
                ToolDispatchRequest(
                    tool_calls=(
                        ToolCall("ok", "calculator", {"expression": "6 * 7"}),
                        ToolCall("bad", "missing", {}),
                    ),
                    observer=observer,
                    budget=BudgetTracker(BudgetLimits(max_tool_calls=3)),
                    step=1,
                    step_started_at=started_at,
                    turn_started_at=started_at,
                )
            )

        self.assertEqual([message.tool_call_id for message in messages], ["ok", "bad"])
        self.assertEqual(json.loads(messages[0].content), {"ok": True, "result": 42})
        self.assertFalse(json.loads(messages[1].content)["ok"])
        self.assertEqual(hooks.results, [("ok", True), ("bad", False)])
        self.assertEqual([message.tool_call_id for message, _ in observer.messages], ["ok", "bad"])
        event_types = [event_type for event_type, _, _ in observer.events]
        self.assertIn("tool.completed", event_types)
        self.assertIn("tool.failed", event_types)
        self.assertEqual(event_types[-1], "step.ended")


if __name__ == "__main__":
    unittest.main()
