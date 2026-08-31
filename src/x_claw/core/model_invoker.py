"""One model-call lifecycle shared by Agent and Supervisor runtimes."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from .events import RuntimeObserver
from .models import Message, ModelResponse
from .protocols import LLMProvider
from .streaming import StreamHandler, generate_with_stream

BeforeModelCall = Callable[[Any], Awaitable[None]]
AfterModelCall = Callable[[ModelResponse], Awaitable[None]]
ValidateModelResponse = Callable[[ModelResponse], None]


@dataclass(frozen=True, slots=True)
class ModelInvocationRequest:
    provider: LLMProvider
    messages: tuple[Message, ...]
    tools: tuple[dict[str, Any], ...]
    observer: RuntimeObserver
    stage: str
    step: int | None = None
    snapshot: Any = None
    fallback_from: str | None = None
    fallback_reason: str | None = None


@dataclass(frozen=True, slots=True)
class ModelInvocationHooks:
    before_call: BeforeModelCall | None = None
    after_call: AfterModelCall | None = None
    stream_handler: StreamHandler | None = None
    validate_response: ValidateModelResponse | None = None


@dataclass(frozen=True, slots=True)
class ModelStreamEvents:
    prefix: str
    emit_deltas: bool = True
    cancelled_at: str = "model_stream"


@dataclass(frozen=True, slots=True)
class ModelInvocationResult:
    response: ModelResponse
    provider: LLMProvider
    snapshot: Any
    duration_ms: float
    time_to_first_token_ms: float | None
    chunk_count: int
    output_chars: int
    partial_output: str


@dataclass(frozen=True, slots=True)
class ModelInvocationFailure:
    snapshot: Any
    duration_ms: float
    time_to_first_token_ms: float | None
    chunk_count: int
    output_chars: int
    partial_output: str


_FAILURE_ATTRIBUTE = "_x_claw_model_invocation_failure"


def invocation_failure(error: BaseException) -> ModelInvocationFailure | None:
    return getattr(error, _FAILURE_ATTRIBUTE, None)


class ModelInvoker:
    """Invoke one provider call and own its cross-cutting lifecycle."""

    async def invoke(
        self,
        request: ModelInvocationRequest,
        *,
        hooks: ModelInvocationHooks | None = None,
        stream_events: ModelStreamEvents | None = None,
    ) -> ModelInvocationResult:
        hooks = hooks or ModelInvocationHooks()
        snapshot = request.snapshot or _capture_model_request(request)
        started_at = time.monotonic()
        first_chunk_at: float | None = None
        chunk_count = 0
        output_chars = 0
        streamed_parts: list[str] = []
        model_invoked = False
        model_call_recorded = False

        async def handle_delta(delta: str) -> None:
            nonlocal first_chunk_at, chunk_count, output_chars
            if first_chunk_at is None:
                first_chunk_at = time.monotonic()
            chunk_count += 1
            output_chars += len(delta)
            streamed_parts.append(delta)
            if stream_events is not None and stream_events.emit_deltas:
                request.observer.emit(
                    f"{stream_events.prefix}.delta",
                    {
                        "content": delta,
                        "chunk_index": chunk_count,
                        "output_chars": output_chars,
                    },
                    step=request.step,
                )
            if hooks.stream_handler is not None:
                await hooks.stream_handler(delta)

        try:
            if hooks.before_call is not None:
                await hooks.before_call(snapshot)
            if stream_events is not None:
                request.observer.emit(
                    f"{stream_events.prefix}.started",
                    {
                        "provider": request.provider.name,
                        "model": request.provider.model,
                    },
                    step=request.step,
                )
            model_invoked = True
            should_stream = hooks.stream_handler is not None or stream_events is not None
            response = await generate_with_stream(
                request.provider,
                request.messages,
                request.tools,
                handle_delta if should_stream else None,
            )
            if hooks.validate_response is not None:
                hooks.validate_response(response)
            duration_ms = _elapsed_ms(started_at)
            first_token_ms = _first_token_ms(started_at, first_chunk_at)
            _record_model_call(
                request,
                status="completed",
                response=response,
                duration_ms=duration_ms,
                time_to_first_token_ms=first_token_ms,
                chunk_count=chunk_count,
                snapshot=snapshot,
            )
            model_call_recorded = True
            if hooks.after_call is not None:
                await hooks.after_call(response)
        except asyncio.CancelledError as error:
            failure = _failure(
                snapshot,
                started_at,
                first_chunk_at,
                chunk_count,
                output_chars,
                streamed_parts,
            )
            setattr(error, _FAILURE_ATTRIBUTE, failure)
            if model_invoked and not model_call_recorded:
                _record_model_call(
                    request,
                    status="cancelled",
                    error={"error": "CancelledError", "message": "模型调用已取消"},
                    duration_ms=failure.duration_ms,
                    time_to_first_token_ms=failure.time_to_first_token_ms,
                    chunk_count=chunk_count,
                    partial_output=failure.partial_output,
                    snapshot=snapshot,
                )
            if stream_events is not None and model_invoked and not model_call_recorded:
                request.observer.emit(
                    f"{stream_events.prefix}.cancelled",
                    {
                        "cancelled_at": stream_events.cancelled_at,
                        **_stream_payload(failure),
                    },
                    step=request.step,
                )
            raise
        except Exception as error:
            failure = _failure(
                snapshot,
                started_at,
                first_chunk_at,
                chunk_count,
                output_chars,
                streamed_parts,
            )
            setattr(error, _FAILURE_ATTRIBUTE, failure)
            if model_invoked and not model_call_recorded:
                details = _failure_details(error, failure.duration_ms)
                _record_model_call(
                    request,
                    status="failed",
                    error=details,
                    duration_ms=failure.duration_ms,
                    time_to_first_token_ms=failure.time_to_first_token_ms,
                    chunk_count=chunk_count,
                    partial_output=failure.partial_output,
                    snapshot=snapshot,
                )
                if stream_events is not None:
                    request.observer.emit(
                        f"{stream_events.prefix}.failed",
                        {
                            "error": type(error).__name__,
                            "message": str(error),
                            **_stream_payload(failure),
                        },
                        step=request.step,
                    )
            raise

        result = ModelInvocationResult(
            response=response,
            provider=request.provider,
            snapshot=snapshot,
            duration_ms=duration_ms,
            time_to_first_token_ms=first_token_ms,
            chunk_count=chunk_count,
            output_chars=output_chars,
            partial_output="".join(streamed_parts),
        )
        if stream_events is not None:
            request.observer.emit(
                f"{stream_events.prefix}.completed",
                {
                    "chunk_count": result.chunk_count,
                    "output_chars": result.output_chars,
                    "time_to_first_token_ms": result.time_to_first_token_ms,
                    "stream_duration_ms": result.duration_ms,
                },
                step=request.step,
            )
        return result


def _capture_model_request(request: ModelInvocationRequest):
    capture = getattr(request.observer, "capture_model_request", None)
    if capture is None:
        return None
    return capture(
        request.messages,
        request.tools,
        step=request.step,
        stage=request.stage,
        provider=request.provider.name,
        model=request.provider.model,
        fallback_from=request.fallback_from,
        fallback_reason=request.fallback_reason,
    )


def _record_model_call(
    request: ModelInvocationRequest,
    *,
    status: str,
    **details,
) -> None:
    record = getattr(request.observer, "record_model_call", None)
    if record is not None:
        record(
            request.messages,
            request.tools,
            status=status,
            step=request.step,
            stage=request.stage,
            **details,
        )


def _failure(
    snapshot,
    started_at: float,
    first_chunk_at: float | None,
    chunk_count: int,
    output_chars: int,
    streamed_parts: list[str],
) -> ModelInvocationFailure:
    return ModelInvocationFailure(
        snapshot=snapshot,
        duration_ms=_elapsed_ms(started_at),
        time_to_first_token_ms=_first_token_ms(started_at, first_chunk_at),
        chunk_count=chunk_count,
        output_chars=output_chars,
        partial_output="".join(streamed_parts),
    )


def _failure_details(error: Exception, duration_ms: float) -> dict[str, Any]:
    details: dict[str, Any] = {
        "error": type(error).__name__,
        "message": str(error),
        "duration_ms": duration_ms,
    }
    for attribute in ("category", "retryable", "status_code", "attempts"):
        value = getattr(error, attribute, None)
        if value is not None:
            details[attribute] = value
    details["retry_count"] = max(int(details.get("attempts", 1)) - 1, 0)
    return details


def _stream_payload(failure: ModelInvocationFailure) -> dict[str, Any]:
    return {
        "chunk_count": failure.chunk_count,
        "output_chars": failure.output_chars,
        "time_to_first_token_ms": failure.time_to_first_token_ms,
        "stream_duration_ms": failure.duration_ms,
    }


def _elapsed_ms(started_at: float) -> float:
    return round((time.monotonic() - started_at) * 1000, 3)


def _first_token_ms(started_at: float, first_chunk_at: float | None) -> float | None:
    if first_chunk_at is None:
        return None
    return round((first_chunk_at - started_at) * 1000, 3)


__all__ = [
    "ModelInvocationFailure",
    "ModelInvocationHooks",
    "ModelInvocationRequest",
    "ModelInvocationResult",
    "ModelInvoker",
    "ModelStreamEvents",
    "invocation_failure",
]
