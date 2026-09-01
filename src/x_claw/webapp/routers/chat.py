"""Explicit HTTP flow for conversations, streaming and cancellation."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from ...application import ChatCommand, MultiAgentCommand
from ...application.runtime import conversations, inbox, request_tasks
from ...observability import system_logger
from ...runtime.config import config
from ...storage.runtime import approvals, runs, sessions
from ..schemas import CancelRequest, ChatRequest, MultiRunRequest
from ..utils.streaming import (
    relay_stream,
    sse,
    stream_channel,
    turn_payload,
    web_approval_handler,
)


def build_chat_router() -> APIRouter:
    router = APIRouter(prefix="/v1", tags=["chat"])

    @router.post("/chat")
    async def chat(body: ChatRequest, request: Request):
        return await _run_json(
            body,
            request,
            mode="single_agent",
            config=config,
            conversations=conversations,
            request_tasks=request_tasks,
            sessions=sessions,
            approvals=approvals,
            runs=runs,
        )

    @router.post("/chat/stream")
    async def chat_stream(body: ChatRequest, request: Request):
        return _run_stream(
            body,
            request,
            mode="single_agent",
            config=config,
            conversations=conversations,
            request_tasks=request_tasks,
            sessions=sessions,
            approvals=approvals,
            runs=runs,
        )

    @router.post("/multi-run")
    async def multi_run(body: MultiRunRequest, request: Request):
        return await _run_json(
            body,
            request,
            mode="multi_agent",
            config=config,
            conversations=conversations,
            request_tasks=request_tasks,
            sessions=sessions,
            approvals=approvals,
            runs=runs,
        )

    @router.post("/multi-run/stream")
    async def multi_run_stream(body: MultiRunRequest, request: Request):
        return _run_stream(
            body,
            request,
            mode="multi_agent",
            config=config,
            conversations=conversations,
            request_tasks=request_tasks,
            sessions=sessions,
            approvals=approvals,
            runs=runs,
        )

    @router.delete("/requests/{request_id}")
    async def cancel_request(request_id: str):
        cancelled = inbox.cancel(request_id, "user_cancelled")
        if not cancelled:
            raise HTTPException(404, "运行中的请求不存在")
        return {"request_id": request_id, "status": "cancelling"}

    @router.post("/requests/{request_id}/cancel")
    async def cancel_request_with_reason(request_id: str, body: CancelRequest):
        cancelled = inbox.cancel(request_id, body.reason)
        if not cancelled:
            raise HTTPException(404, "运行中的请求不存在")
        return {
            "request_id": request_id,
            "status": "cancelling",
            "reason": body.reason,
        }

    return router


async def _run_json(
    body,
    request,
    *,
    mode,
    config,
    conversations,
    request_tasks,
    sessions,
    approvals,
    runs,
):
    request_id = request.state.request_id
    session_id = body.session_id
    if session_id is None:
        session_id = sessions.create(title=body.message[:80])
    elif not sessions.exists(session_id):
        raise HTTPException(404, f"Session 不存在: {session_id}")

    command = _command_from_request(
        body.model_copy(update={"session_id": session_id}),
        mode,
    )
    _log_received(command, request_id, mode=mode, streaming=False, config=config)
    approval_handler = web_approval_handler(
        request_id,
        None,
        approvals=approvals,
        timeout_seconds=config.approval_timeout_seconds,
    )

    async def execute_in_session():
        async with request_tasks.session_turn(session_id):
            history = sessions.get_history(session_id)
            if mode == "single_agent":
                return await conversations.chat(
                    command,
                    history,
                    request_id,
                    approval_handler=approval_handler,
                    interaction_source="web",
                )
            return await conversations.multi(
                command,
                request_id,
                approval_handler=approval_handler,
                interaction_source="web",
            )

    task = request_tasks.create(request_id, execute_in_session())
    try:
        result = await task
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except asyncio.CancelledError:
        raise HTTPException(409, "请求已取消")
    except Exception as exc:
        system_logger.info(
            "interaction.failed",
            {"error": type(exc).__name__, "message": str(exc)},
            source="web",
            session_id=session_id,
            request_id=request_id,
        )
        raise HTTPException(
            500,
            f"内部执行失败，请查看 Request {request_id} 的日志",
        ) from exc

    system_logger.info(
        "response.formatting.started",
        {"format": "json", "streaming": False},
        source="web",
        session_id=result.session_id,
        run_id=result.run_id,
        request_id=request_id,
    )
    payload = turn_payload(result, request_id, runs)
    system_logger.info(
        "response.returned",
        {
            "format": "json",
            "answer_chars": len(result.answer),
            "response_keys": list(payload),
        },
        source="web",
        session_id=result.session_id,
        run_id=result.run_id,
        request_id=request_id,
    )
    return payload


def _run_stream(
    body,
    request,
    *,
    mode,
    config,
    conversations,
    request_tasks,
    sessions,
    approvals,
    runs,
):
    request_id = request.state.request_id
    session_id = body.session_id
    title = body.message[:80] if mode == "single_agent" else f"multi: {body.message[:72]}"
    if session_id is None:
        session_id = sessions.create(title=title)
    elif not sessions.exists(session_id):
        raise HTTPException(404, f"Session 不存在: {session_id}")

    command = _command_from_request(
        body.model_copy(update={"session_id": session_id}),
        mode,
    )
    _log_received(command, request_id, mode=mode, streaming=True, config=config)

    async def events():
        yield sse({"type": "request", "request_id": request_id})
        yield sse({"type": "session", "session_id": session_id})

        channel, handle_delta, event_listener, detach = stream_channel(
            config.stream_queue_maxsize
        )
        approval_handler = web_approval_handler(
            request_id,
            event_listener,
            approvals=approvals,
            timeout_seconds=config.approval_timeout_seconds,
        )
        async def execute_in_session():
            async with request_tasks.session_turn(session_id):
                history = sessions.get_history(session_id)
                if mode == "single_agent":
                    return await conversations.chat(
                        command,
                        history,
                        request_id,
                        stream_handler=handle_delta,
                        event_listener=event_listener,
                        approval_handler=approval_handler,
                        interaction_source="web",
                    )
                return await conversations.multi(
                    command,
                    request_id,
                    stream_handler=handle_delta,
                    event_listener=event_listener,
                    approval_handler=approval_handler,
                    interaction_source="web",
                )

        task = request_tasks.create(request_id, execute_in_session())
        async for event in relay_stream(
            request,
            request_id,
            task,
            channel,
            runs=runs,
            detach=detach,
        ):
            yield event

        status = _task_status(task)
        system_logger.info(
            "response.streaming.closed",
            {"format": "sse", "status": status},
            source="web",
            session_id=session_id,
            request_id=request_id,
        )

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _task_status(task) -> str:
    if not task.done():
        return "detached"
    if task.cancelled():
        return "cancelled"
    if task.exception() is not None:
        return "failed"
    return "completed"


def _log_received(command, request_id, *, mode, streaming, config):
    details = {
        "endpoint": (
            "/v1/chat" if mode == "single_agent" else "/v1/multi-run"
        ) + ("/stream" if streaming else ""),
        "mode": mode,
        "streaming": streaming,
        "message_chars": len(command.message),
    }
    if mode == "single_agent":
        details["agent"] = command.agent or config.default_agent
    else:
        details.update(
            supervisor=command.supervisor,
            worker_count=len(command.workers or []),
        )
    system_logger.info(
        "interaction.received",
        details,
        source="web",
        session_id=command.session_id,
        request_id=request_id,
        provider=command.provider,
        model=command.model,
    )


def _command_from_request(body, mode):
    if mode == "single_agent":
        return ChatCommand(
            message=body.message,
            session_id=body.session_id,
            agent=body.agent,
            provider=body.provider,
            model=body.model,
        )
    return MultiAgentCommand(
        message=body.message,
        session_id=body.session_id,
        supervisor=body.supervisor,
        workers=tuple(body.workers) if body.workers else None,
        provider=body.provider,
        model=body.model,
    )
