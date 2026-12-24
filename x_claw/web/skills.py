"""Local single-user skill management and learning diagnostics."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from x_claw.skills.schema import SkillDefinition
from x_claw.skills.validator import validate_definition


router = APIRouter(prefix="/api/skills")
Status = Literal["candidate", "active", "disabled"]


class CreateSkill(BaseModel):
    model_config = ConfigDict(extra="forbid")
    definition: SkillDefinition
    status: Status = "candidate"


class UpdateSkill(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    definition: SkillDefinition | None = None
    status: Status | None = None


class RestoreSkill(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    expected_version: int = Field(ge=1)


def validate(request, definition):
    try:
        return validate_definition(definition, request.app.state.agent.tools)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


async def get_skill(request, identity):
    row = await request.app.state.skills.get(str(identity))
    if row is None:
        raise HTTPException(404, "Skill not found")
    return row


def wake(request):
    if request.app.state.skill_worker:
        request.app.state.skill_worker.wake()


@router.get("")
async def list_skills(request: Request, include_deleted: bool = False):
    return await request.app.state.skills.list(include_deleted=include_deleted)


@router.get("/catalog")
async def catalog(request: Request):
    settings = request.app.state.settings
    return {"tools": request.app.state.agent.tools.catalog, "enabled": settings.skills_enabled,
            "learning_enabled": settings.skills_enabled and settings.skill_learning_enabled,
            "min_experiences": settings.skill_min_experiences}


@router.get("/jobs")
async def jobs(request: Request):
    return await request.app.state.skill_jobs.recent()


@router.get("/jobs/{job_id}")
async def job(request: Request, job_id: UUID):
    item = await request.app.state.skill_jobs.get(str(job_id))
    if item is None:
        raise HTTPException(404, "Skill learning job not found")
    return item


@router.get("/experiences")
async def experiences(request: Request):
    return await request.app.state.skills.experiences()


@router.post("")
async def create(request: Request, body: CreateSkill):
    definition = body.definition.model_dump()
    report = validate(request, definition)
    existing = next((row for row in await request.app.state.skills.list(include_deleted=True) if row["name"] == definition["name"]), None)
    if existing and not existing["deleted"]:
        raise HTTPException(409, "Skill exists; update using its current version")
    try:
        row = await request.app.state.skills.save(definition, status=body.status, validation=report,
                                                 expected_version=existing["version"] if existing else 0)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    wake(request)
    return row


@router.get("/{skill_id}")
async def get(request: Request, skill_id: UUID):
    return await get_skill(request, skill_id)


@router.patch("/{skill_id}")
async def update(request: Request, skill_id: UUID, body: UpdateSkill):
    row = await get_skill(request, skill_id)
    definition = body.definition.model_dump() if body.definition else row["definition"]
    report = validate(request, definition)
    try:
        result = await request.app.state.skills.save(definition, skill_id=str(skill_id), expected_version=body.expected_version,
                                                    status=body.status or row["status"], validation=report)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    wake(request)
    return result


@router.get("/{skill_id}/versions")
async def versions(request: Request, skill_id: UUID):
    await get_skill(request, skill_id)
    return await request.app.state.skills.versions(str(skill_id))


@router.post("/{skill_id}/restore")
async def restore(request: Request, skill_id: UUID, body: RestoreSkill):
    await get_skill(request, skill_id)
    versions = await request.app.state.skills.versions(str(skill_id))
    old = next((row for row in versions if row["version"] == body.version), None)
    if old is None:
        raise HTTPException(404, "Skill version not found")
    validate(request, old["definition"])
    try:
        return await request.app.state.skills.restore(str(skill_id), body.version, expected_version=body.expected_version)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.delete("/{skill_id}")
async def delete(request: Request, skill_id: UUID):
    if not await request.app.state.skills.delete(str(skill_id)):
        raise HTTPException(404, "Skill not found")
    return {"deleted": True}
