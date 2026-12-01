"""SSE transport helpers used by single- and multi-Agent routes."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from typing import Any

from fastapi import Request

from ...core.events import EventType
from .trace import trace_projector

LIVE_EVENT_TYPES = {
    EventType.TURN_STARTED,
    EventType.TURN_ENDED,
    EventType.STEP_STARTED,
    EventType.STEP_ENDED,
    "run.started",
    "intent.detected",
    "model.selected",
    "agent.resolved",
    "model.transition",
    "context.overflow.recovered",
    "context.prepared",
    "model.requested",
    "model.stream.started",
    "model.stream.completed",
    "model.stream.failed",
    "model.stream.cancelled",
    EventType.TOOL_STARTED,
    EventType.TOOL_COMPLETED,
    EventType.TOOL_FAILED,
    EventType.TOOL_CANCELLED,
    EventType.TOOL_APPROVAL_GRANTED,
    EventType.TOOL_APPROVAL_DENIED,
    "approval.required",
    "agent.planning.started",
    "agent.planning.completed",
    "agent.task.created",
    "agent.task.started",
    "agent.task.completed",
    "agent.task.failed",
    "agent.worker.cancelled",
    "agent.delegation.completed",
    "agent.synthesis.started",
    "agent.synthesis.stream.started",
    "agent.synthesis.stream.completed",
    "agent.synthesis.stream.cancelled",
    "run.completed",
    "run.cancelled",
    "run.failed",
    "reasoning.summary",
    "budget.prepared",
    "budget.usage",
    "budget.exceeded",
    "agent.phase.changed",
    "multi_agent.budget.prepared",
    "multi_agent.budget.allocated",
    "multi_agent.budget.usage",
    "multi_agent.budget.exceeded",
}

CONTROL_EVENT_TYPES = {
    "approval.required",
    "run.completed",
    "run.cancelled",
    "run.failed",
    EventType.TOOL_APPROVAL_GRANTED,
    EventType.TOOL_APPROVAL_DENIED,
}


def turn_payload(result, request_id: str, runs):
    if getattr(result, "mode", None) == "clarify":
        return {"request_id": request_id, "session_id": result.session_id,
                "run_id": None, "answer": result.answer, "mode": "clarify",
                "logs": None, "metrics": None}
    return {
        "request_id": request_id,
        "session_id": result.session_id,
        "run_id": result.run_id,
        "answer": result.answer,
        "logs": {
            "system": str(result.log_path),
            "model_calls": (
                str(result.model_log_path) if result.model_log_path else None
            ),
        },
        "metrics": runs.metrics(
            result.run_id, include_children=True
        ),
    }


def stream_channel(maxsize: int):
    channel: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=maxsize)
    state = {"detached": False}

    async def handle_delta(delta: str) -> None:
        if not state["detached"]:
            await channel.put({"type": "chunk", "content": delta})

    def event_listener(event_type, payload, step, run_id) -> None:
        if event_type not in LIVE_EVENT_TYPES or state["detached"]:
            return
        try:
            item = {
                "type": "run_event",
                "event": event_type,
                "payload": payload,
                "step": step,
                "run_id": run_id,
            }
            projected = trace_projector.project(
                event_type,
                payload,
                step=step,
                run_id=run_id,
            )
            if projected is not None:
                item.update(projected)
            channel.put_nowait(item)
        except asyncio.QueueFull:
            if event_type in CONTROL_EVENT_TYPES:
                asyncio.get_running_loop().create_task(channel.put(item))

    def detach() -> None:
        state["detached"] = True

    return channel, handle_delta, event_listener, detach


def web_approval_handler(
    request_id,
    event_listener,
    *,
    approvals,
    timeout_seconds: float,
):
    async def handle(tool_name, arguments, context) -> bool:
        approval = approvals.create(
            request_id=request_id,
            session_id=context.session_id,
            run_id=context.run_id,
            tool_call_id=context.tool_call_id,
            tool_name=tool_name,
            arguments=arguments,
            timeout_seconds=timeout_seconds,
        )
        if event_listener is not None:
            event_listener(
                "approval.required",
                {
                    "approval_id": approval["id"],
                    "tool_call_id": context.tool_call_id,
                    "tool_name": tool_name,
                    "arguments": arguments,
                    "expires_at": approval["expires_at"],
                },
                None,
                context.run_id,
            )
        return await approvals.wait(approval["id"], timeout_seconds)

    return handle


async def relay_stream(
    request,
    request_id,
    task,
    channel,
    *,
    runs=None,
    detach=None,
):
    partial_output = False
    try:
        while not task.done() or not channel.empty():
            if await request.is_disconnected():
                if detach is not None:
                    detach()
                return
            try:
                item = await asyncio.wait_for(channel.get(), timeout=0.1)
            except TimeoutError:
                continue
            partial_output = partial_output or item.get("type") == "chunk"
            yield sse(item)
        result = await task
    except asyncio.CancelledError:
        if task.cancelled():
            yield sse({"type": "cancelled", "request_id": request_id})
            return
        raise
    except Exception as exc:
        yield sse(
            {
                "type": "error",
                "request_id": request_id,
                "error": "InternalExecutionError",
                "message": f"内部执行失败，请查看 Request {request_id} 的日志",
                "partial": partial_output,
            }
        )
        return
    finally:
        if not task.done() and detach is None:
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
    yield sse({"type": "done", **turn_payload(result, request_id, runs)})


def sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
