import unittest
from dataclasses import FrozenInstanceError

from x_claw.agents import AgentSpec
from x_claw.agents.loop import AgentLoop
from x_claw.application import TurnRequest
from x_claw.core.models import Message, ModelResponse
from x_claw.core.react import ReActAgent
from x_claw.providers.fake import FakeProvider
from x_claw.tools import ToolRegistry


class AgentStructureTest(unittest.IsolatedAsyncioTestCase):
    async def test_agent_spec_context_and_loop_have_distinct_roles(self) -> None:
        spec = AgentSpec(name="assistant", description="general assistant")
        provider = FakeProvider(
            [ModelResponse(Message(role="assistant", content="ok"))]
        )
        request = TurnRequest(
            session_id="session-a",
            request_id="request-a",
            query="hello",
            history=(Message(role="user", content="earlier"),),
            agent_spec=spec,
            provider=provider,
            interaction_source="web",
        )
        loop = AgentLoop(provider, ToolRegistry())

        self.assertEqual(request.agent_spec.name, "assistant")
        self.assertEqual(request.provider.name, "fake")
        self.assertEqual(request.provider.model, "scripted-fake")
        self.assertEqual(request.history[0].content, "earlier")
        self.assertIs(AgentLoop, ReActAgent)
        self.assertEqual(type(loop).__name__, "AgentLoop")
        answer, _ = await loop.run(request.query, request.history)
        self.assertEqual(answer, "ok")

        with self.assertRaises(FrozenInstanceError):
            request.query = "mutated"


if __name__ == "__main__":
    unittest.main()
