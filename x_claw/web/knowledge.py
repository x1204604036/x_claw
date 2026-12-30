"""Knowledge management API. Same local single-user trust model as the app."""
import sqlite3

from fastapi import APIRouter, HTTPException, Request, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from x_claw.web.routes import STATIC_DIR

router = APIRouter()


def service(request):
    if not request.app.state.settings.knowledge.enabled:
        raise HTTPException(409, 'Knowledge base is disabled')
    return request.app.state.knowledge


class BaseInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class ImportInput(BaseModel):
    url: str = Field(min_length=1, max_length=4096)
    knowledge_base_id: str = Field(default='default', min_length=1, max_length=100)


@router.get('/knowledge')
async def page():
    return FileResponse(STATIC_DIR / 'knowledge.html')


@router.get('/api/knowledge/bases')
async def bases(request: Request):
    return await service(request).store.bases()


@router.post('/api/knowledge/bases', status_code=201)
async def create_base(body: BaseInput, request: Request):
    try:
        return await service(request).store.create_base(body.name)
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post('/api/knowledge/imports', status_code=202)
async def import_url(body: ImportInput, request: Request):
    try:
        return await service(request).import_url(body.url, body.knowledge_base_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get('/api/knowledge/imports')
async def jobs(request: Request):
    return await service(request).store.jobs()


@router.get('/api/knowledge/imports/{job_id}')
async def job(job_id: str, request: Request):
    result = await service(request).store.job(job_id)
    if result is None:
        raise HTTPException(404, 'Import job not found')
    return result


@router.post('/api/knowledge/imports/{job_id}/retry', status_code=202)
async def retry(job_id: str, request: Request):
    target = service(request)
    try:
        await target.store.retry(job_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    target.wake.set()
    return await target.store.job(job_id)


@router.get('/api/knowledge/documents')
async def documents(request: Request, knowledge_base_id: str = 'default'):
    return await service(request).store.documents(knowledge_base_id)


@router.get('/api/knowledge/documents/{document_id}')
async def document(document_id: str, request: Request, version_id: str | None = None,
                   ordinal: int | None = Query(default=None, ge=0)):
    result = await service(request).store.read(document_id, version_id, ordinal)
    if result is None:
        raise HTTPException(404, 'Document version or chunk not found')
    return result


@router.delete('/api/knowledge/documents/{document_id}')
async def delete(document_id: str, request: Request):
    try:
        deleted = await service(request).store.delete(document_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not deleted:
        raise HTTPException(404, 'Document not found')
    return {'deleted': True}


@router.get('/api/knowledge/search')
async def search(request: Request, query: str = Query(min_length=1, max_length=2000),
                 knowledge_base_id: str = 'default', limit: int = Query(default=5, ge=1, le=10)):
    try:
        return await service(request).search(query, knowledge_base_id, limit)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
