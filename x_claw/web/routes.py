"""HTTP routes and request/response contracts."""
from pathlib import Path
from typing import Literal
import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from x_claw.agent.react import AgentError
from x_claw.models.accounting import BudgetExceeded

logger = logging.getLogger(__name__)
router = APIRouter()
STATIC_DIR = Path(__file__).parent / "static"


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


class ChatRequest(BaseModel):
    model: str | None = None
    messages: list[Message] = Field(min_length=1)


@router.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@router.get("/runs")
async def runs_page():
    return FileResponse(STATIC_DIR / "runs.html")


@router.get("/memories")
async def memories_page():
    return FileResponse(STATIC_DIR / "memories.html")


@router.get("/skills")
async def skills_page():
    return FileResponse(STATIC_DIR / "skills.html")


@router.get('/persona')
async def persona_page():
    return FileResponse(STATIC_DIR / 'persona.html')


@router.get("/api/models")
async def models(request: Request):
    return {"models": request.app.state.models.available(), "default": request.app.state.settings.default_model}


@router.get('/health/live')
async def live():
    return {'status': 'alive'}


@router.get('/health/ready')
async def ready(request: Request):
    from fastapi.responses import JSONResponse
    healthy = request.app.state.ready and all(not t.done() for t in request.app.state.background_tasks)
    try:
        version = await request.app.state.sessions.store._call(lambda db: db.execute('SELECT version FROM schema_versions WHERE version=2').fetchone())
        healthy = healthy and version is not None
    except Exception:
        healthy = False
    return JSONResponse(status_code=200 if healthy else 503, content={
        'status': 'ready' if healthy else 'unavailable',
        'active_requests': request.app.state.admission.active,
        'request_limit': request.app.state.admission.limit})


@router.get('/api/usage')
async def usage(request: Request):
    return await request.app.state.models.accounting.summary()


@router.post("/api/chat")
async def chat(body: ChatRequest, request: Request):
    if request.app.state.settings.tool_policy or request.app.state.settings.max_run_cost or request.app.state.settings.max_run_tokens or request.app.state.settings.max_run_model_calls:
        raise HTTPException(409, 'Tool policy requires the session chat API for durable approvals and recovery')
    if body.messages[-1].role != "user":
        raise HTTPException(422, "last message must be from user")
    model = body.model or request.app.state.settings.default_model
    if model not in {item["name"] for item in request.app.state.models.available()}:
        raise HTTPException(400, f"Model unavailable: {model}")
    try:
        sessions = request.app.state.sessions
        skills = await sessions.skill_retriever.search(body.messages[-1].content) if sessions.skill_retriever else []
        persona = await sessions.persona.snapshot() if sessions.persona else None
        options = {"context": sessions.context, "model_config": request.app.state.settings.models[model], "skills": skills, 'persona': persona} if skills or persona is not None else {}
        result = await request.app.state.agent.run(model, [message.model_dump() for message in body.messages], **options)
        if persona is not None:
            result['persona'] = {'revisions': {name: persona[name]['revision'] for name in ('user', 'soul')}, 'warnings': persona['errors']}
        return {"model": model, **result}
    except BudgetExceeded as exc:
        raise HTTPException(429, str(exc)) from exc
    except AgentError as exc:
        raise HTTPException(504, str(exc)) from exc
    except Exception as exc:
        logger.exception("chat failure")
        raise HTTPException(502, "Model request failed") from exc
