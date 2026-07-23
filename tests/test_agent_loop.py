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

    async def test_streaming_continues_after_a_tool_call(self) -> None:
        provider = FakeProvider(
            [
                ModelResponse(
                    Message(
                        role="assistant",
                        tool_calls=[
                            ToolCall(
                                id="call-1",
                                name="calculator",
                                arguments={"expression": "20 + 22"},
                            )
                        ],
                    )
                ),
                ModelResponse(Message(role="assistant", content="最终结果是 42")),
            ]
        )
        tools = ToolRegistry()
        tools.register(CalculatorTool())
        chunks: list[str] = []

        async def collect(delta: str) -> None:
            chunks.append(delta)

        answer, _ = await AgentRuntime(provider, tools).run(
            "帮我计算",
            stream_handler=collect,
        )

        self.assertEqual(answer, "最终结果是 42")
        self.assertEqual("".join(chunks), answer)
        self.assertEqual(len(provider.requests), 2)


if __name__ == "__main__":
    unittest.main()
