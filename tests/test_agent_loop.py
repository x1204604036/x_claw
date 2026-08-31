import unittest

from x_claw.core.context import ContextCompactor
from x_claw.core.events import NullObserver
from x_claw.core.models import Message, ModelResponse, ToolCall
from x_claw.core.model_invoker import ModelInvoker
from x_claw.core.react import ReActAgent
from x_claw.core.tool_dispatcher import ToolCallDispatcher
from x_claw.agents.hooks import AgentLoopHooks
from x_claw.providers.errors import ProviderRateLimitError, ProviderResponseError
from x_claw.providers.fake import FakeProvider
from x_claw.tools import CalculatorTool, ToolRegistry


class AgentLoopTest(unittest.IsolatedAsyncioTestCase):
    async def test_agent_loop_uses_the_injected_tool_dispatcher(self) -> None:
        class CountingDispatcher(ToolCallDispatcher):
            def __init__(self, executor) -> None:
                super().__init__(executor)
                self.calls = 0

            async def dispatch(self, request):
                self.calls += 1
                return await super().dispatch(request)

        provider = FakeProvider(
            [
                ModelResponse(
                    Message(
                        role="assistant",
                        tool_calls=[
                            ToolCall("call-1", "calculator", {"expression": "6 * 7"})
                        ],
                    )
                ),
                ModelResponse(Message(role="assistant", content="42")),
            ]
        )
        tools = ToolRegistry()
        tools.register(CalculatorTool())
        loop = ReActAgent(provider, tools)
        dispatcher = CountingDispatcher(loop.tool_executor)

        answer, _ = await ReActAgent(
            provider,
            tools,
            tool_executor=loop.tool_executor,
            tool_dispatcher=dispatcher,
        ).run("计算")

        self.assertEqual(answer, "42")
        self.assertEqual(dispatcher.calls, 1)

    async def test_agent_loop_uses_the_injected_model_invoker(self) -> None:
        class CountingInvoker(ModelInvoker):
            def __init__(self) -> None:
                self.calls = 0

            async def invoke(self, request, **kwargs):
                self.calls += 1
                return await super().invoke(request, **kwargs)

        invoker = CountingInvoker()
        provider = FakeProvider(
            [ModelResponse(Message(role="assistant", content="through invoker"))]
        )

        answer, _history = await ReActAgent(
            provider,
            ToolRegistry(),
            model_invoker=invoker,
        ).run("hello")

        self.assertEqual(answer, "through invoker")
        self.assertEqual(invoker.calls, 1)

    async def test_retryable_provider_error_switches_to_fallback_model(self) -> None:
        class FailingProvider:
            name = "qwen"
            model = "model-a"

            async def generate(self, messages, tools):
                raise ProviderRateLimitError("rate limited", retryable=True)

        class CaptureObserver(NullObserver):
            def __init__(self) -> None:
                self.events = []

            def emit(self, event_type, payload, *, step=None) -> None:
                self.events.append((event_type, payload))

        fallback = FakeProvider(
            [ModelResponse(Message(role="assistant", content="fallback ok"))]
        )
        fallback.name = "qwen"
        fallback.model = "model-b"
        observer = CaptureObserver()

        answer, _ = await ReActAgent(
            FailingProvider(),
            ToolRegistry(),
            fallback_providers=(fallback,),
        ).run("hello", observer=observer)

        self.assertEqual(answer, "fallback ok")
        transition = next(
            payload
            for event_type, payload in observer.events
            if event_type == "model.transition"
        )
        self.assertEqual(
            transition,
            {
                "from_provider": "qwen",
                "from_model": "model-a",
                "to_provider": "qwen",
                "to_model": "model-b",
                "reason": "rate_limit",
                "attempt": 1,
            },
        )

    async def test_retryable_provider_errors_try_the_full_fallback_chain(self) -> None:
        class FailingProvider:
            def __init__(self, model):
                self.name = "qwen"
                self.model = model

            async def generate(self, messages, tools):
                raise ProviderResponseError("temporary", retryable=True)

        final = FakeProvider(
            [ModelResponse(Message(role="assistant", content="third model answer"))]
        )
        final.name = "qwen"
        final.model = "model-c"
        loop = ReActAgent(
            FailingProvider("model-a"),
            ToolRegistry(),
            fallback_providers=(FailingProvider("model-b"), final),
        )

        answer, _ = await loop.run("hello")

        self.assertEqual(answer, "third model answer")
        self.assertEqual(loop.provider.model, "model-a")

    async def test_reused_loop_resets_fallback_state(self) -> None:
        class FailingPrimary:
            name = "qwen"
            model = "primary"

            def __init__(self) -> None:
                self.calls = 0

            async def generate(self, messages, tools):
                self.calls += 1
                raise ProviderRateLimitError("rate limited", retryable=True)

        primary = FailingPrimary()
        fallback = FakeProvider(
            [
                ModelResponse(Message(role="assistant", content="fallback one")),
                ModelResponse(Message(role="assistant", content="fallback two")),
            ]
        )
        fallback.name = "qwen"
        fallback.model = "fallback"
        loop = ReActAgent(
            primary,
            ToolRegistry(),
            fallback_providers=(fallback,),
        )

        first, _ = await loop.run("first")
        second, _ = await loop.run("second")

        self.assertEqual([first, second], ["fallback one", "fallback two"])
        self.assertEqual(primary.calls, 2)
        self.assertIs(loop.provider, primary)

    async def test_steer_message_is_injected_before_the_next_step(self) -> None:
        provider = FakeProvider(
            [
                ModelResponse(
                    Message(
                        role="assistant",
                        tool_calls=[
                            ToolCall(
                                id="call-1",
                                name="calculator",
                                arguments={"expression": "1 + 1"},
                            )
                        ],
                    )
                ),
                ModelResponse(Message(role="assistant", content="changed")),
            ]
        )
        tools = ToolRegistry()
        tools.register(CalculatorTool())
        polls = 0

        def consume_steers():
            nonlocal polls
            polls += 1
            return ("请改用简短回答",) if polls == 2 else ()

        await ReActAgent(
            provider,
            tools,
            steer_supplier=consume_steers,
        ).run("calculate")

        second_request = provider.requests[1]
        self.assertTrue(
            any(
                message.role == "user" and message.content == "[steer] 请改用简短回答"
                for message in second_request
            )
        )

    async def test_context_overflow_compacts_and_retries_once(self) -> None:
        class OverflowOnceProvider:
            name = "fake"
            model = "fake-model"

            def __init__(self) -> None:
                self.requests = []

            async def generate(self, messages, tools):
                self.requests.append(list(messages))
                if len(self.requests) == 1:
                    raise ProviderResponseError(
                        "context_length_exceeded: prompt is too long",
                        status_code=400,
                    )
                return ModelResponse(Message(role="assistant", content="已恢复"))

        provider = OverflowOnceProvider()
        history = [
            Message(role="user", content="旧问题"),
            Message(role="assistant", content="旧回答" * 200),
        ]

        answer, _ = await ReActAgent(
            provider,
            ToolRegistry(),
            context_compactor=ContextCompactor(max_messages=2, max_tokens=80),
        ).run("继续", history)

        self.assertEqual(answer, "已恢复")
        self.assertEqual(len(provider.requests), 2)
        self.assertLess(len(provider.requests[1]), len(provider.requests[0]))

    async def test_lifecycle_hooks_follow_the_real_react_sequence(self) -> None:
        calls: list[str] = []

        class RecordingHooks(AgentLoopHooks):
            async def before_step(self, context) -> None:
                calls.append(f"before_step:{context.step}")

            async def before_model_request(self, context) -> None:
                calls.append(f"before_model:{context.step}")

            async def before_tool_call(self, context) -> None:
                calls.append(f"before_tool:{context.tool_call.name}")

            async def after_tool_call(self, context) -> None:
                calls.append(f"after_tool:{context.success}")

            async def before_turn_end(self, context) -> None:
                calls.append(f"turn_end:{context.status}:{context.steps}")

        provider = FakeProvider(
            [
                ModelResponse(
                    Message(
                        role="assistant",
                        tool_calls=[
                            ToolCall(
                                id="call-1",
                                name="calculator",
                                arguments={"expression": "40 + 2"},
                            )
                        ],
                    )
                ),
                ModelResponse(Message(role="assistant", content="42")),
            ]
        )
        tools = ToolRegistry()
        tools.register(CalculatorTool())

        answer, _ = await ReActAgent(provider, tools, hooks=RecordingHooks()).run(
            "calculate"
        )

        self.assertEqual(answer, "42")
        self.assertEqual(
            calls,
            [
                "before_step:1",
                "before_model:1",
                "before_tool:calculator",
                "after_tool:True",
                "before_step:2",
                "before_model:2",
                "turn_end:completed:2",
            ],
        )

    async def test_model_error_hook_runs_before_failed_turn_end(self) -> None:
        calls: list[str] = []

        class RecordingHooks(AgentLoopHooks):
            async def on_model_error(self, context) -> None:
                calls.append(f"model_error:{type(context.error).__name__}")

            async def before_turn_end(self, context) -> None:
                calls.append(f"turn_end:{context.status}")

        provider = FakeProvider([])

        with self.assertRaisesRegex(RuntimeError, "没有剩余"):
            await ReActAgent(
                provider,
                ToolRegistry(),
                hooks=RecordingHooks(),
            ).run("fail")

        self.assertEqual(
            calls,
            ["model_error:RuntimeError", "turn_end:failed"],
        )

    async def test_empty_length_response_is_not_treated_as_success(self) -> None:
        provider = FakeProvider(
            [
                ModelResponse(
                    Message(role="assistant", content=""),
                    finish_reason="length",
                )
            ]
        )

        with self.assertRaisesRegex(ProviderResponseError, "上下文已满"):
            await ReActAgent(provider, ToolRegistry()).run("继续")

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

        answer, history = await ReActAgent(provider, tools).run("帮我算一下")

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

        answer, _ = await ReActAgent(provider, tools).run(
            "帮我计算",
            stream_handler=collect,
        )

        self.assertEqual(answer, "最终结果是 42")
        self.assertEqual("".join(chunks), answer)
        self.assertEqual(len(provider.requests), 2)


if __name__ == "__main__":
    unittest.main()
