"""Stateful session API."""
import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from x_claw.agent.react import AgentError
from x_claw.context.builder import ContextTooLong
from x_claw.memory.service import SessionConflict


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/sessions")


class SessionChatRequest(BaseModel):
    client_message_id: UUID
    model: str | None = None
    content: str = Field(min_length=1)


@router.post("")
async def create_session(request: Request):
    return await request.app.state.sessions.create()


@router.get("/{session_id}")
async def get_session(session_id: UUID, request: Request):
    result = await request.app.state.sessions.get(str(session_id))
    if result is None:
        raise HTTPException(404, "Session not found")
    return result


@router.delete("/{session_id}")
async def delete_session(session_id: UUID, request: Request):
    if not await request.app.state.sessions.delete(str(session_id)):
        raise HTTPException(404, "Session not found")
    return {"deleted": True}


@router.get("/{session_id}/runs")
async def list_runs(session_id: UUID, request: Request):
    if await request.app.state.sessions.store.get_session(str(session_id)) is None:
        raise HTTPException(404, "Session not found")
    return {"runs": await request.app.state.sessions.store.list_runs(str(session_id))}


@router.get("/{session_id}/runs/{run_id}")
async def get_run(session_id: UUID, run_id: UUID, request: Request):
    run = await request.app.state.sessions.store.get_run(str(session_id), str(run_id))
    if run is None:
        raise HTTPException(404, "Run not found")
    return run


@router.post("/{session_id}/chat")
async def session_chat(session_id: UUID, body: SessionChatRequest, request: Request):
    model = body.model or request.app.state.settings.default_model
    if model not in {item["name"] for item in request.app.state.models.available()}:
        raise HTTPException(400, f"Model unavailable: {model}")
    try:
        return await request.app.state.sessions.chat(str(session_id), str(body.client_message_id), model, body.content)
    except KeyError as exc:
        raise HTTPException(404, "Session not found") from exc
    except SessionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ContextTooLong as exc:
        raise HTTPException(413, str(exc)) from exc
    except (AgentError, TimeoutError) as exc:
        raise HTTPException(504, str(exc)) from exc
    except Exception as exc:
        logger.exception("session chat failure")
        raise HTTPException(502, "Model request failed") from exc
