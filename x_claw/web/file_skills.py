"""Read-only skill inspection; edit SKILL.md files in the workspace."""
from fastapi import APIRouter, Request, HTTPException
from yaml import YAMLError

router = APIRouter(prefix="/api/skills")


@router.get("")
async def list_skills(request: Request):
    return await request.app.state.skills.list()


@router.get("/catalog")
async def catalog(request: Request):
    return {"enabled": request.app.state.settings.skills_enabled,
            "root": str(request.app.state.skills.root), "storage": "filesystem"}


@router.get("/{name}")
async def get_skill(request: Request, name: str):
    try:
        return await request.app.state.skills.load(name)
    except (ValueError, OSError, YAMLError) as exc:
        raise HTTPException(404, str(exc)) from exc
