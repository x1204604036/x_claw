import os
import time
import unittest

from x_claw.config import AppConfig
from x_claw.core.models import Message
from x_claw.providers import create_provider

RUN_LIVE = os.getenv("X_CLAW_RUN_LIVE_TESTS") == "1"
LIVE_PROVIDER = os.getenv("X_CLAW_LIVE_PROVIDER", "qwen").lower()


def selected(name: str) -> bool:
    return LIVE_PROVIDER in {name, "all"}


class LiveProviderStreamingTest(unittest.IsolatedAsyncioTestCase):
    async def assert_live_conversation(self, provider_name: str) -> None:
        provider = create_provider(AppConfig.load(), provider_name)
        first_events = [
            event
            async for event in provider.stream(
                [
                    Message(
                        role="user",
                        content="请只回复英文标记 STREAM_ONE，不要添加其他内容。",
                    )
                ],
                [],
            )
        ]
        first_chunks = [event.delta for event in first_events if event.delta]
        first_response = first_events[-1].response
        self.assertTrue(first_chunks)
        self.assertIsNotNone(first_response)
        self.assertIn("STREAM_ONE", first_response.message.content or "")

        started_at = time.monotonic()
        first_chunk_at = None
        second_events = []
        async for event in provider.stream(
            [
                Message(
                    role="user",
                    content="请只回复英文标记 STREAM_ONE，不要添加其他内容。",
                ),
                first_response.message,
                Message(
                    role="user",
                    content="上一轮的英文标记是什么？只回复该标记。",
                ),
            ],
            [],
        ):
            if event.delta and first_chunk_at is None:
                first_chunk_at = time.monotonic()
            second_events.append(event)

        second_response = second_events[-1].response
        self.assertIsNotNone(first_chunk_at)
        self.assertGreaterEqual(first_chunk_at - started_at, 0)
        self.assertIsNotNone(second_response)
        self.assertIn("STREAM_ONE", second_response.message.content or "")
        self.assertGreaterEqual(second_response.usage.output_tokens, 0)

    @unittest.skipUnless(
        RUN_LIVE and selected("qwen") and os.getenv("DASHSCOPE_API_KEY"),
        "设置 X_CLAW_RUN_LIVE_TESTS=1、Qwen 选择和 DASHSCOPE_API_KEY 后运行",
    )
    async def test_qwen_real_stream_and_multi_turn_context(self) -> None:
        await self.assert_live_conversation("qwen")

    @unittest.skipUnless(
        RUN_LIVE and selected("ollama"),
        "设置 X_CLAW_RUN_LIVE_TESTS=1 且选择 ollama 后运行",
    )
    async def test_ollama_real_stream_and_multi_turn_context(self) -> None:
        await self.assert_live_conversation("ollama")


if __name__ == "__main__":
    unittest.main()
