import unittest

from x_claw.core.agent_state import AgentRunState
from x_claw.core.budget import BudgetLimits
from x_claw.core.events import NullObserver
from x_claw.core.models import Message
from x_claw.providers.fake import FakeProvider


class AgentRunStateTest(unittest.TestCase):
    def test_start_creates_an_isolated_run_from_primary_provider(self) -> None:
        primary = FakeProvider([])
        fallback = FakeProvider([])
        history = [Message(role="assistant", content="old answer")]

        state = AgentRunState.start(
            user_input="new question",
            history=history,
            system_prompt="system",
            observer=NullObserver(),
            budget_limits=BudgetLimits(max_model_requests=3),
            primary_provider=primary,
            fallback_providers=(fallback,),
        )

        self.assertEqual(
            [message.role for message in state.messages],
            ["system", "assistant", "user"],
        )
        self.assertEqual(state.messages[0].content, "system")
        self.assertEqual(state.messages[-1].content, "new question")
        self.assertIsNot(state.messages, history)
        self.assertIs(state.active_provider, primary)
        self.assertEqual(state.fallback_index, 0)
        self.assertEqual(state.budget.limits.max_model_requests, 3)

    def test_start_preserves_an_existing_system_message(self) -> None:
        primary = FakeProvider([])

        state = AgentRunState.start(
            user_input="question",
            history=[Message(role="system", content="existing system")],
            system_prompt="replacement",
            observer=NullObserver(),
            budget_limits=BudgetLimits(),
            primary_provider=primary,
        )

        self.assertEqual(
            [message.content for message in state.messages],
            ["existing system", "question"],
        )

    def test_fallback_progress_is_local_to_the_run(self) -> None:
        primary = FakeProvider([])
        first = FakeProvider([])
        second = FakeProvider([])
        state = AgentRunState.start(
            user_input="question",
            history=(),
            system_prompt="system",
            observer=NullObserver(),
            budget_limits=BudgetLimits(),
            primary_provider=primary,
            fallback_providers=(first, second),
        )

        self.assertIs(state.next_fallback(retryable=True), first)
        self.assertIs(state.active_provider, first)
        self.assertEqual(state.fallback_index, 1)
        self.assertIs(state.next_fallback(retryable=True), second)
        self.assertIsNone(state.next_fallback(retryable=True))

    def test_non_retryable_error_does_not_consume_fallback(self) -> None:
        primary = FakeProvider([])
        fallback = FakeProvider([])
        state = AgentRunState.start(
            user_input="question",
            history=(),
            system_prompt="system",
            observer=NullObserver(),
            budget_limits=BudgetLimits(),
            primary_provider=primary,
            fallback_providers=(fallback,),
        )

        self.assertIsNone(state.next_fallback(retryable=False))
        self.assertEqual(state.fallback_index, 0)
        self.assertIs(state.active_provider, primary)


if __name__ == "__main__":
    unittest.main()
