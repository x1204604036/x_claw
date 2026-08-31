import unittest

from x_claw.core.model_invoker import (
    ModelInvocationHooks,
    ModelInvocationRequest,
    ModelInvoker,
    ModelStreamEvents,
    invocation_failure,
)
from x_claw.core.models import Message, ModelResponse, Usage
from x_claw.providers.fake import FakeProvider


class RecordingObserver:
    def __init__(self) -> None:
        self.events = []
        self.captures = []
        self.calls = []

    def emit(self, event_type, payload, *, step=None) -> None:
        self.events.append((event_type, payload, step))

    def capture_model_request(
        self,
        messages,
        tools,
        *,
        step,
        stage,
        provider,
        model,
        fallback_from=None,
        fallback_reason=None,
    ):
        snapshot = {
            "model_call_id": f"call-{len(self.captures) + 1}",
            "provider": provider,
            "model": model,
            "stage": stage,
        }
        self.captures.append(
            {
                "messages": tuple(messages),
                "tools": tuple(tools),
                "step": step,
                "stage": stage,
                "provider": provider,
                "model": model,
                "fallback_from": fallback_from,
                "fallback_reason": fallback_reason,
            }
        )
        return snapshot

    def record_model_call(self, messages, tools, **details) -> None:
        self.calls.append(
            {
                "messages": tuple(messages),
                "tools": tuple(tools),
                **details,
            }
        )


class ModelInvokerTest(unittest.IsolatedAsyncioTestCase):
    async def test_success_runs_hooks_streams_and_records_one_call(self) -> None:
        provider = FakeProvider(
            [
                ModelResponse(
                    Message(role="assistant", content="streamed answer"),
                    usage=Usage(input_tokens=12, output_tokens=4),
                )
            ]
        )
        observer = RecordingObserver()
        lifecycle = []
        chunks = []

        async def before_call(snapshot) -> None:
            lifecycle.append(("before", snapshot["model_call_id"]))

        async def after_call(response) -> None:
            lifecycle.append(("after", response.usage.output_tokens))

        async def handle_delta(delta: str) -> None:
            chunks.append(delta)

        result = await ModelInvoker().invoke(
            ModelInvocationRequest(
                provider=provider,
                messages=(Message(role="user", content="hello"),),
                tools=(),
                observer=observer,
                stage="test.stage",
                step=2,
            ),
            hooks=ModelInvocationHooks(
                before_call=before_call,
                after_call=after_call,
                stream_handler=handle_delta,
            ),
            stream_events=ModelStreamEvents(prefix="model.stream"),
        )

        self.assertEqual(result.response.message.content, "streamed answer")
        self.assertEqual("".join(chunks), "streamed answer")
        self.assertEqual(lifecycle, [("before", "call-1"), ("after", 4)])
        self.assertGreater(result.duration_ms, 0)
        self.assertGreaterEqual(result.chunk_count, 1)
        self.assertEqual(result.output_chars, len("streamed answer"))
        self.assertEqual(len(observer.captures), 1)
        self.assertEqual(len(observer.calls), 1)
        self.assertEqual(observer.calls[0]["status"], "completed")
        self.assertEqual(observer.calls[0]["stage"], "test.stage")
        event_names = [event_type for event_type, _payload, _step in observer.events]
        self.assertEqual(event_names[0], "model.stream.started")
        self.assertIn("model.stream.delta", event_names)
        self.assertEqual(event_names[-1], "model.stream.completed")

    async def test_failure_records_original_error_and_exposes_progress(self) -> None:
        class FailingProvider:
            name = "fake"
            model = "failing-model"

            async def generate(self, messages, tools):
                raise RuntimeError("provider failed")

        observer = RecordingObserver()

        with self.assertRaisesRegex(RuntimeError, "provider failed") as raised:
            await ModelInvoker().invoke(
                ModelInvocationRequest(
                    provider=FailingProvider(),
                    messages=(Message(role="user", content="hello"),),
                    tools=(),
                    observer=observer,
                    stage="test.failure",
                )
            )

        failure = invocation_failure(raised.exception)
        self.assertIsNotNone(failure)
        self.assertEqual(failure.chunk_count, 0)
        self.assertEqual(failure.partial_output, "")
        self.assertEqual(len(observer.calls), 1)
        self.assertEqual(observer.calls[0]["status"], "failed")
        self.assertEqual(observer.calls[0]["error"]["error"], "RuntimeError")


if __name__ == "__main__":
    unittest.main()
