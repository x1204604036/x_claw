"""Schedule management and retained execution history."""
from datetime import datetime
import math
import re
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from yaml import YAMLError

from x_claw.web.routes import STATIC_DIR

router = APIRouter()


class ScheduleDefinition(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=120)
    skill: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=120)
    inputs: dict = Field(default_factory=dict)
    kind: Literal['once', 'interval', 'daily']
    timezone: str = Field(default='Asia/Shanghai', max_length=100)
    run_at: float | None = None
    interval_seconds: int | None = Field(default=None, ge=60, le=31536000)
    daily_time: str | None = None
    enabled: bool = True

    @model_validator(mode='after')
    def valid(self):
        import json
        try:
            ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError('Unknown IANA time zone') from exc
        if len(json.dumps(self.inputs, allow_nan=False).encode()) > 20000:
            raise ValueError('Inputs exceed 20000 bytes')
        if self.kind == 'once':
            if self.run_at is None or not math.isfinite(self.run_at):
                raise ValueError('run_at must be a finite UTC epoch timestamp')
            try:
                datetime.fromtimestamp(self.run_at)
            except (ValueError, OverflowError, OSError) as exc:
                raise ValueError('run_at is outside the supported range') from exc
        if self.kind == 'interval' and self.interval_seconds is None:
            raise ValueError('interval_seconds is required')
        if self.kind == 'daily' and (not self.daily_time or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', self.daily_time)):
            raise ValueError('daily_time must be HH:MM')
        return self


async def validate_target(request, body):
    if not request.app.state.settings.skills_enabled:
        raise HTTPException(409, 'Skills are disabled')
    if body.model not in {item['name'] for item in request.app.state.models.available()}:
        raise HTTPException(422, 'Model unavailable')
    try:
        await request.app.state.skills.load(body.skill)
    except (ValueError, OSError, YAMLError) as exc:
        raise HTTPException(422, 'Skill unavailable') from exc


@router.get('/schedules')
async def page():
    return FileResponse(STATIC_DIR / 'schedules.html')


@router.get('/api/schedules')
async def plans(request: Request):
    return await request.app.state.schedules.plans()


@router.get('/api/schedules/runs')
async def history(request: Request, schedule_id: UUID | None = None,
                  limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
    return await request.app.state.schedules.history(str(schedule_id) if schedule_id else None, limit, offset)


@router.post('/api/schedules')
async def create(request: Request, body: ScheduleDefinition):
    await validate_target(request, body)
    try:
        result = await request.app.state.schedules.save(body.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    request.app.state.schedule_worker.wake.set()
    return result


@router.put('/api/schedules/{plan_id}')
async def update(plan_id: UUID, request: Request, body: ScheduleDefinition):
    await validate_target(request, body)
    try:
        return await request.app.state.schedules.save(body.model_dump(), str(plan_id))
    except KeyError as exc:
        raise HTTPException(404, 'Schedule not found') from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class Toggle(BaseModel):
    enabled: bool


@router.patch('/api/schedules/{plan_id}')
async def toggle(plan_id: UUID, request: Request, body: Toggle):
    try:
        return await request.app.state.schedules.toggle(str(plan_id), body.enabled)
    except KeyError as exc:
        raise HTTPException(404, 'Schedule not found') from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.delete('/api/schedules/{plan_id}')
async def delete(plan_id: UUID, request: Request):
    if not await request.app.state.schedules.delete(str(plan_id)):
        raise HTTPException(404, 'Schedule not found')
    return {'deleted': True}


@router.post('/api/schedules/{plan_id}/trigger')
async def trigger(plan_id: UUID, request: Request):
    try:
        run_id = await request.app.state.schedules.trigger(str(plan_id))
    except KeyError as exc:
        raise HTTPException(404, 'Schedule not found') from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    request.app.state.schedule_worker.wake.set()
    return {'id': run_id, 'status': 'pending'}
