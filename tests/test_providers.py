import asyncio
import os
import unittest
from unittest.mock import patch

from x_claw.config import ProviderConfig
from x_claw.core.models import Message, ModelResponse, ModelStreamEvent
from x_claw.core.react import ReActAgent
from x_claw.providers.errors import (
    ProviderAuthenticationError,
    ProviderRateLimitError,
)
from x_claw.providers.retry import RetryingProvider
from x_claw.providers.concurrency import ConcurrencyLimitedProvider
from x_claw.tools import ToolRegistry
from x_claw.providers.ollama import OllamaProvider
from x_claw.providers.qwen import QwenProvider
from x_claw.providers.http import _is_local_url


class ProviderContractTest(unittest.TestCase):
    def test_local_model_urls_bypass_environment_proxy(self) -> None:
        self.assertTrue(_is_local_url("http://localhost:11434/api/chat"))
        self.assertTrue(_is_local_url("http://127.0.0.1:11434/api/chat"))
        self.assertFalse(_is_local_url("https://api.openai.com/v1/chat"))

    def test_qwen_uses_openai_tool_schema_and_thinking_flag(self) -> None:
        provider = QwenProvider(
            ProviderConfig(
                name="qwen",
                base_url="https://example.test/v1",
                model="qwen-test",
                api_key_env="DASHSCOPE_API_KEY",
            )
        )
        payload = provider._build_payload(
            [Message(role="user", content="2+2")],
            [
                {
                    "name": "calculator",
                    "description": "calculate",
                    "input_schema": {"type": "object"},
                }
            ],
        )

        self.assertEqual(payload["model"], "qwen-test")
        self.assertFalse(payload["enable_thinking"])
        self.assertEqual(payload["tools"][0]["function"]["name"], "calculator")

    def test_ollama_parses_native_response(self) -> None:
        provider = OllamaProvider(
            ProviderConfig(
                name="ollama",
                base_url="http://localhost:11434",
                model="qwen2.5:3b",
            )
        )
        response = provider._parse_response(
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "calculator",
                                "arguments": {"expression": "2+2"},
                            }
                        }
                    ],
                },
                "done": True,
            }
        )

        self.assertEqual(response.message.tool_calls[0].name, "calculator")

    def test_ollama_payload_applies_context_and_output_limits(self) -> None:
        provider = OllamaProvider(
            ProviderConfig(
                name="ollama",
                base_url="http://localhost:11434",
                model="qwen-test",
                context_window=8192,
                max_output_tokens=1536,
            )
        )

        payload = provider._build_payload(
            [Message(role="user", content="hello")],
            [],
        )

        self.assertEqual(payload["options"]["num_ctx"], 8192)
        self.assertEqual(payload["options"]["num_predict"], 1536)

    def test_missing_api_key_has_non_retryable_category(self) -> None:
        provider = QwenProvider(
            ProviderConfig(
                name="qwen",
                base_url="https://example.test/v1",
                model="qwen-test",
                api_key_env="MISSING_X_CLAW_TEST_KEY",
            )
        )
        with self.assertRaises(ProviderAuthenticationError) as caught:
            provider._api_key()
        self.assertFalse(caught.exception.retryable)


class ProviderStreamingTest(unittest.IsolatedAsyncioTestCase):
    async def test_qwen_accumulates_text_usage_and_tool_call_deltas(self) -> None:
        provider = QwenProvider(
            ProviderConfig(
                name="qwen",
                base_url="https://example.test/v1",
                model="qwen-test",
                api_key_env="X_CLAW_STREAM_TEST_KEY",
            )
        )

        async def fake_stream(*args, **kwargs):
            yield {
                "choices": [
                    {
                        "delta": {
                            "content": "正在",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call-1",
                                    "function": {
                                        "name": "calculator",
                                        "arguments": '{"expression":',
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
            yield {
                "choices": [
                    {
                        "delta": {
                            "content": "计算",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "function": {"arguments": '"2+2"}'},
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            }
            yield {
                "choices": [],
                "usage": {"prompt_tokens": 8, "completion_tokens": 3},
            }

        with (
            patch.dict(os.environ, {"X_CLAW_STREAM_TEST_KEY": "test"}),
            patch(
                "x_claw.providers.openai_compatible.stream_json",
                fake_stream,
            ),
        ):
            events = [
                event
                async for event in provider.stream(
                    [Message(role="user", content="2+2")],
                    [],
                )
            ]

        self.assertEqual([event.delta for event in events[:-1]], ["正在", "计算"])
        response = events[-1].response
        self.assertIsNotNone(response)
        self.assertEqual(response.message.content, "正在计算")
        self.assertEqual(response.message.tool_calls[0].arguments, {"expression": "2+2"})
        self.assertEqual(response.usage.input_tokens, 8)
        self.assertEqual(response.finish_reason, "tool_calls")

    async def test_ollama_accumulates_ndjson_chunks(self) -> None:
        provider = OllamaProvider(
            ProviderConfig(
                name="ollama",
                base_url="http://localhost:11434",
                model="qwen2.5:3b",
            )
        )

        async def fake_stream(*args, **kwargs):
            yield {"message": {"content": "本地"}}
            yield {"message": {"content": "回答"}}
            yield {
                "message": {"content": ""},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 5,
                "eval_count": 2,
            }

        with patch("x_claw.providers.ollama.stream_json", fake_stream):
            events = [
                event
                async for event in provider.stream(
                    [Message(role="user", content="你好")],
                    [],
                )
            ]

        self.assertEqual([event.delta for event in events[:-1]], ["本地", "回答"])
        self.assertEqual(events[-1].response.message.content, "本地回答")
        self.assertEqual(events[-1].response.usage.output_tokens, 2)


class RetryingProviderTest(unittest.IsolatedAsyncioTestCase):
    async def test_retries_retryable_errors_and_records_attempts(self) -> None:
        class FlakyProvider:
            name = "flaky"
            model = "test"

            def __init__(self) -> None:
                self.calls = 0

            async def generate(self, messages, tools):
                self.calls += 1
                if self.calls < 3:
                    raise ProviderRateLimitError("slow down", retryable=True)
                return ModelResponse(Message(role="assistant", content="ok"))

        inner = FlakyProvider()
        provider = RetryingProvider(
            inner,
            max_retries=2,
            base_delay_seconds=0,
        )
        response = await provider.generate([Message(role="user", content="hi")], [])

        self.assertEqual(inner.calls, 3)
        self.assertEqual(response.attempts, 3)
        self.assertEqual(response.retry_count, 2)

    async def test_does_not_retry_authentication_errors(self) -> None:
        class RejectedProvider:
            name = "rejected"
            model = "test"

            def __init__(self) -> None:
                self.calls = 0

            async def generate(self, messages, tools):
                self.calls += 1
                raise ProviderAuthenticationError("bad key")

        inner = RejectedProvider()
        provider = RetryingProvider(
            inner,
            max_retries=3,
            base_delay_seconds=0,
        )
        with self.assertRaises(ProviderAuthenticationError) as caught:
            await provider.generate([Message(role="user", content="hi")], [])

        self.assertEqual(inner.calls, 1)
        self.assertEqual(caught.exception.attempts, 1)

    async def test_final_failure_is_classified_in_react_event(self) -> None:
        class AlwaysLimited:
            name = "limited"
            model = "test"

            async def generate(self, messages, tools):
                raise ProviderRateLimitError("slow down", retryable=True)

        class Observer:
            def __init__(self) -> None:
                self.events = []

            def emit(self, event_type, payload, *, step=None):
                self.events.append((event_type, payload))

            def record_message(self, message, *, step=None):
                pass

        provider = RetryingProvider(
            AlwaysLimited(),
            max_retries=2,
            base_delay_seconds=0,
        )
        observer = Observer()
        react_agent = ReActAgent(provider, ToolRegistry())
        with self.assertRaises(ProviderRateLimitError):
            await react_agent.run("hello", observer=observer)

        failure = next(
            payload for event, payload in observer.events if event == "model.failed"
        )
        self.assertEqual(failure["category"], "rate_limit")
        self.assertEqual(failure["attempts"], 3)
        self.assertEqual(failure["retry_count"], 2)
        self.assertTrue(failure["retryable"])

    async def test_concurrency_gate_limits_parallel_requests(self) -> None:
        class MeasuredProvider:
            name = "measured"
            model = "test"

            def __init__(self) -> None:
                self.active = 0
                self.max_active = 0

            async def generate(self, messages, tools):
                self.active += 1
                self.max_active = max(self.max_active, self.active)
                await asyncio.sleep(0.02)
                self.active -= 1
                return ModelResponse(Message(role="assistant", content="ok"))

        inner = MeasuredProvider()
        gate = asyncio.Semaphore(1)
        first = ConcurrencyLimitedProvider(inner, gate)
        second = ConcurrencyLimitedProvider(inner, gate)
        responses = await asyncio.gather(
            first.generate([Message(role="user", content="one")], []),
            second.generate([Message(role="user", content="two")], []),
        )

        self.assertEqual(inner.max_active, 1)
        self.assertGreater(responses[1].queue_wait_ms, 0)

    async def test_stream_retries_only_before_output_is_emitted(self) -> None:
        class FlakyStream:
            name = "flaky-stream"
            model = "test"

            def __init__(self) -> None:
                self.calls = 0

            async def stream(self, messages, tools):
                self.calls += 1
                if self.calls == 1:
                    raise ProviderRateLimitError("slow down", retryable=True)
                yield ModelStreamEvent(delta="ok")
                yield ModelStreamEvent(
                    response=ModelResponse(Message(role="assistant", content="ok"))
                )

        inner = FlakyStream()
        provider = RetryingProvider(inner, max_retries=1, base_delay_seconds=0)
        events = [
            event
            async for event in provider.stream(
                [Message(role="user", content="hi")],
                [],
            )
        ]

        self.assertEqual(inner.calls, 2)
        self.assertEqual(events[0].delta, "ok")
        self.assertEqual(events[-1].response.attempts, 2)


if __name__ == "__main__":
    unittest.main()
