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


class UpdateMemory(BaseModel):
    content: str = Field(min_length=1, max_length=2000)


@router.get("")
async def list_memories(request: Request):
    return await request.app.state.memories.list("local")


@router.post("")
async def create_memory(body: CreateMemory, request: Request):
    try:
        return await request.app.state.memories.upsert("local", body.category, body.key, body.content)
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
    return result


@router.delete("/{memory_id}")
async def delete_memory(memory_id: UUID, request: Request):
    if not await request.app.state.memories.delete("local", str(memory_id)):
        raise HTTPException(404, "Memory not found")
    return {"deleted": True}
