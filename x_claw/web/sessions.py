"""Stateful session API."""
import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from x_claw.agent.acceptance import validate_contract
from x_claw.models.accounting import BudgetExceeded

from x_claw.agent.react import AgentError
from x_claw.context.builder import ContextTooLong
from x_claw.memory.service import SessionConflict
from x_claw.agent.runtime import RunRuntime, RunSuspended


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/sessions")


class SessionChatRequest(BaseModel):
    client_message_id: UUID
    model: str | None = None
    content: str = Field(min_length=1)
    acceptance: dict = Field(default_factory=dict)

    @field_validator('acceptance')
    @classmethod
    def valid_acceptance(cls, value):
        try:
            validate_contract(value)
        except Exception as exc:
            raise ValueError('Invalid acceptance contract') from exc
        return value


@router.post("")
async def create_session(request: Request):
    return await request.app.state.sessions.create()


@router.get('')
async def list_sessions(request: Request, session_id: str = Query(default='', max_length=36),
                        limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0)):
    return await request.app.state.sessions.store.list_sessions(session_id, limit=limit, offset=offset)


@router.get('/{session_id}/history')
async def session_history(session_id: UUID, request: Request,
                          limit: int = Query(default=100, ge=1, le=200), offset: int = Query(default=0, ge=0)):
    result = await request.app.state.sessions.store.session_history(str(session_id), limit=limit, offset=offset)
    if result is None:
        raise HTTPException(404, 'Session not found')
    return result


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
    runtime = RunRuntime(request.app.state.sessions.store, str(run_id), request.app.state.agent.tools)
    run['executions'] = await runtime.ledger()
    run['resumable'] = run['status'] not in {'succeeded', 'acceptance_failed'} and await runtime.load() is not None
    run['usage'] = await request.app.state.models.accounting.summary(str(run_id))
    return run


@router.post("/{session_id}/chat")
async def session_chat(session_id: UUID, body: SessionChatRequest, request: Request):
    model = body.model or request.app.state.settings.default_model
    if model not in {item["name"] for item in request.app.state.models.available()}:
        raise HTTPException(400, f"Model unavailable: {model}")
    try:
        return await request.app.state.sessions.chat(str(session_id), str(body.client_message_id), model, body.content, acceptance=body.acceptance)
    except BudgetExceeded as exc:
        raise HTTPException(429, str(exc)) from exc
    except RunSuspended as exc:
        runs = await request.app.state.sessions.store.list_runs(str(session_id))
        run = next(r for r in runs if r['client_message_id'] == str(body.client_message_id))
        return JSONResponse(status_code=202, content={'run_id': run['id'], 'status': exc.status})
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


class ExecutionDecision(BaseModel):
    execution_id: str = Field(min_length=1, max_length=128)


class Reconciliation(ExecutionDecision):
    result: str | None = Field(default=None, max_length=100_000)
    not_executed: bool = False


async def owned_run(request, session_id, run_id):
    service = request.app.state.sessions
    run = await service.store.get_run(str(session_id), str(run_id))
    if run is None:
        raise HTTPException(404, 'Run not found')
    return service, run


@router.post('/{session_id}/runs/{run_id}/cancel')
async def cancel_run(session_id: UUID, run_id: UUID, request: Request):
    service, _ = await owned_run(request, session_id, run_id)
    try:
        return await service.cancel_run(str(session_id), str(run_id))
    except SessionConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post('/{session_id}/runs/{run_id}/resume')
async def resume_run(session_id: UUID, run_id: UUID, request: Request):
    service, _ = await owned_run(request, session_id, run_id)
    try:
        return await service.resume_run(str(session_id), str(run_id))
    except BudgetExceeded as exc:
        raise HTTPException(429, str(exc)) from exc
    except RunSuspended as exc:
        return JSONResponse(status_code=202, content={'run_id': str(run_id), 'status': exc.status})
    except SessionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (AgentError, TimeoutError) as exc:
        raise HTTPException(504, str(exc)) from exc
    except Exception as exc:
        logger.exception('resume failed')
        raise HTTPException(502, 'Run resume failed') from exc


@router.post('/{session_id}/runs/{run_id}/approve')
async def approve_run(session_id: UUID, run_id: UUID, body: ExecutionDecision, request: Request):
    service, run = await owned_run(request, session_id, run_id)
    if run['status'] != 'waiting_approval' or str(run_id) in service._active:
        raise HTTPException(409, 'Run is not awaiting approval')
    try:
        await RunRuntime(service.store, str(run_id), service.agent.tools).approve(body.execution_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {'approved': True, 'execution_id': body.execution_id}


@router.post('/{session_id}/runs/{run_id}/reconcile')
async def reconcile_run(session_id: UUID, run_id: UUID, body: Reconciliation, request: Request):
    service, run = await owned_run(request, session_id, run_id)
    if run['status'] == 'succeeded' or str(run_id) in service._active:
        raise HTTPException(409, 'Run cannot be reconciled while active or completed')
    try:
        await RunRuntime(service.store, str(run_id), service.agent.tools).resolve(
            body.execution_id, result=body.result, not_executed=body.not_executed)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {'reconciled': True, 'execution_id': body.execution_id}
