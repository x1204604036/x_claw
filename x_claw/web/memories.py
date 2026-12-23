"""Long-term memory management for the local single-user installation."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field


router = APIRouter(prefix="/api/memories")


class CreateMemory(BaseModel):
    category: Literal["fact", "preference", "goal"] = "fact"
    key: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1, max_length=2000)
    scope: Literal["personal", "project", "global"] = "personal"


class UpdateMemory(BaseModel):
    content: str = Field(min_length=1, max_length=2000)


@router.get("")
async def list_memories(request: Request, include_deleted: bool = False):
    return await request.app.state.memories.list("local", include_deleted=include_deleted)


@router.get("/jobs")
async def list_memory_jobs(request: Request):
    return await request.app.state.sessions.memory_worker.jobs.recent()


@router.get("/jobs/{job_id}")
async def get_memory_job(job_id: UUID, request: Request):
    result = await request.app.state.sessions.memory_worker.jobs.get(str(job_id))
    if result is None:
        raise HTTPException(404, "Memory job not found")
    return result


@router.post("")
async def create_memory(body: CreateMemory, request: Request):
    try:
        result = await request.app.state.memories.upsert("local", body.category, body.key, body.content, scope=body.scope)
        if request.app.state.sessions.semantic:
            request.app.state.sessions.semantic.wake()
        return result
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.patch("/{memory_id}")
async def update_memory(memory_id: UUID, body: UpdateMemory, request: Request):
    try:
        result = await request.app.state.memories.update("local", str(memory_id), body.content)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if result is None:
        raise HTTPException(404, "Memory not found")
    if request.app.state.sessions.semantic:
        request.app.state.sessions.semantic.wake()
    return result


@router.delete("/{memory_id}")
async def delete_memory(memory_id: UUID, request: Request):
    if not await request.app.state.memories.delete("local", str(memory_id)):
        raise HTTPException(404, "Memory not found")
    return {"deleted": True}
