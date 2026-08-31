import unittest

from x_claw.core.budget import BudgetExceeded, BudgetLimits, BudgetTracker
from x_claw.core.models import Message, ModelResponse, Usage
from x_claw.core.react import ReActAgent
from x_claw.providers.fake import FakeProvider
from x_claw.tools import ToolRegistry


class BudgetTrackerTest(unittest.TestCase):
    def test_counts_tokens_tools_and_estimated_cost(self) -> None:
        tracker = BudgetTracker(
            BudgetLimits(
                max_model_requests=2,
                max_tool_calls=2,
                max_total_tokens=100,
                input_cost_per_million=1,
                output_cost_per_million=2,
            )
        )
        tracker.before_model()
        tracker.after_model(Usage(input_tokens=10, output_tokens=5))
        tracker.before_tool()

        snapshot = tracker.snapshot()
        self.assertEqual(snapshot["total_tokens"], 15)
        self.assertEqual(snapshot["tool_calls"], 1)
        self.assertEqual(snapshot["estimated_cost_usd"], 0.00002)

    def test_rejects_tool_over_budget(self) -> None:
        tracker = BudgetTracker(BudgetLimits(max_tool_calls=1))
        tracker.before_tool()
        with self.assertRaises(BudgetExceeded) as caught:
            tracker.before_tool()
        self.assertEqual(caught.exception.dimension, "tool_calls")


class ReActBudgetTest(unittest.IsolatedAsyncioTestCase):
    async def test_react_agent_stops_when_model_exceeds_token_budget(self) -> None:
        class Observer:
            def __init__(self):
                self.events = []

            def emit(self, event_type, payload, *, step=None):
                self.events.append((event_type, payload))

            def record_message(self, message, *, step=None):
                pass

        provider = FakeProvider(
            [
                ModelResponse(
                    Message(role="assistant", content="too many"),
                    usage=Usage(input_tokens=8, output_tokens=8),
                )
            ]
        )
        observer = Observer()
        react_agent = ReActAgent(
            provider,
            ToolRegistry(),
            budget_limits=BudgetLimits(max_total_tokens=10),
        )

        with self.assertRaises(BudgetExceeded):
            await react_agent.run("hello", observer=observer)

        self.assertEqual(react_agent.budget.snapshot()["total_tokens"], 16)
        exceeded = next(
            payload for event, payload in observer.events if event == "budget.exceeded"
        )
        self.assertEqual(exceeded["dimension"], "total_tokens")

    async def test_react_agent_enforces_shared_multi_agent_budget(self) -> None:
        class Observer:
            def __init__(self):
                self.events = []

            def emit(self, event_type, payload, *, step=None):
                self.events.append((event_type, payload))

            def record_message(self, message, *, step=None):
                pass

        provider = FakeProvider(
            [
                ModelResponse(
                    Message(role="assistant", content="worker output"),
                    usage=Usage(input_tokens=8, output_tokens=8),
                )
            ]
        )
        root_observer = Observer()
        root_budget = BudgetTracker(BudgetLimits(max_total_tokens=10))
        react_agent = ReActAgent(
            provider,
            ToolRegistry(),
            budget_limits=BudgetLimits(max_total_tokens=100),
            aggregate_budget=root_budget,
            aggregate_observer=root_observer,
            aggregate_context={"stage": "worker", "task_id": "task-1"},
        )

        with self.assertRaises(BudgetExceeded):
            await react_agent.run("hello")

        event, payload = next(
            item
            for item in root_observer.events
            if item[0] == "multi_agent.budget.exceeded"
        )
        self.assertEqual(event, "multi_agent.budget.exceeded")
        self.assertEqual(payload["stage"], "worker")
        self.assertEqual(payload["task_id"], "task-1")
        self.assertEqual(payload["total_tokens"], 16)


if __name__ == "__main__":
    unittest.main()
