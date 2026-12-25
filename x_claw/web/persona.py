"""Local, single-user editing of canonical USER.md and SOUL.md files."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from x_claw.persona.schema import FIELDS
from x_claw.persona.store import PersonaConflict


router = APIRouter(prefix='/api/persona')
Document = Literal['user', 'soul']


class EditProfile(BaseModel):
    model_config = ConfigDict(extra='forbid')
    raw: str = Field(min_length=1, max_length=8192)
    expected_revision: str | None


class RestoreProfile(BaseModel):
    model_config = ConfigDict(extra='forbid')
    history_id: int = Field(ge=1)
    expected_revision: str | None


class UnlockProfile(BaseModel):
    model_config = ConfigDict(extra='forbid')
    fields: list[str] = Field(min_length=1, max_length=26)
    expected_revision: str


def store_for(request):
    if not request.app.state.settings.persona_enabled:
        raise HTTPException(503, 'Profile loading is disabled by PERSONA_ENABLED')
    return request.app.state.persona


@router.get('')
async def inspect(request: Request):
    state = await store_for(request).inspect()
    return {**state, 'root': str(request.app.state.settings.persona_root),
            'learning_enabled': request.app.state.settings.persona_learning_enabled,
            'allowed_fields': {name: sorted(fields) for name, fields in FIELDS.items()},
            'extensions': {'prefix': 'extra.', 'max_entries': 20, 'max_value_length': 600}}


@router.get('/jobs')
async def jobs(request: Request):
    store_for(request)
    return await request.app.state.persona_jobs.recent()


@router.get('/jobs/{job_id}')
async def job(request: Request, job_id: UUID):
    store_for(request)
    row = await request.app.state.persona_jobs.get(str(job_id))
    if row is None:
        raise HTTPException(404, 'Profile job not found')
    return row


@router.put('/{document}')
async def update(request: Request, document: Document, body: EditProfile):
    try:
        return await store_for(request).update(document, body.raw, expected_revision=body.expected_revision)
    except PersonaConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get('/{document}/history')
async def history(request: Request, document: Document):
    return await store_for(request).history(document)


@router.post('/{document}/unlock')
async def unlock(request: Request, document: Document, body: UnlockProfile):
    try:
        return await store_for(request).unlock(document, body.fields, expected_revision=body.expected_revision)
    except PersonaConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post('/{document}/restore')
async def restore(request: Request, document: Document, body: RestoreProfile):
    try:
        return await store_for(request).restore(document, body.history_id, expected_revision=body.expected_revision)
    except PersonaConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
