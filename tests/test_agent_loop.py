import unittest

from x_claw.core.models import Message, ModelResponse, ToolCall
from x_claw.core.runtime import AgentRuntime
from x_claw.providers.fake import FakeProvider
from x_claw.tools import CalculatorTool, ToolRegistry


class AgentLoopTest(unittest.IsolatedAsyncioTestCase):
    async def test_model_can_call_tool_then_finish(self) -> None:
        provider = FakeProvider(
            [
                ModelResponse(
                    Message(
                        role="assistant",
                        tool_calls=[
                            ToolCall(
                                id="call-1",
                                name="calculator",
                                arguments={"expression": "(12 + 9) * 2"},
                            )
                        ],
                    )
                ),
                ModelResponse(Message(role="assistant", content="结果是 42。")),
            ]
        )
        tools = ToolRegistry()
        tools.register(CalculatorTool())

        answer, history = await AgentRuntime(provider, tools).run("帮我算一下")

        self.assertEqual(answer, "结果是 42。")
        tool_message = next(message for message in history if message.role == "tool")
        self.assertIn('"result": 42', tool_message.content or "")
        self.assertEqual(len(provider.requests), 2)


if __name__ == "__main__":
    unittest.main()

