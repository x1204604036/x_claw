"""Read-only skill inspection; edit SKILL.md files in the workspace."""
from fastapi import APIRouter, Request, HTTPException
from yaml import YAMLError
from uuid import UUID

router = APIRouter(prefix="/api/skills")


@router.get("")
async def list_skills(request: Request):
    return await request.app.state.skills.list()


@router.get("/catalog")
async def catalog(request: Request):
    return {"enabled": request.app.state.settings.skills_enabled,
            "learning_enabled": request.app.state.settings.skills_enabled and request.app.state.settings.skill_learning_enabled,
            "root": str(request.app.state.skills.root), "storage": "filesystem"}


@router.get('/jobs')
async def jobs(request: Request):
    return await request.app.state.skill_jobs.recent()


@router.get('/jobs/{job_id}')
async def job(request: Request, job_id: UUID):
    item = await request.app.state.skill_jobs.get(str(job_id))
    if item is None:
        raise HTTPException(404, 'Skill learning job not found')
    return item


@router.get("/{name}")
async def get_skill(request: Request, name: str):
    try:
        return await request.app.state.skills.load(name)
    except (ValueError, OSError, YAMLError) as exc:
        raise HTTPException(404, str(exc)) from exc
