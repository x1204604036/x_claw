from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, HTTPException

from ...retrieval.runtime import get_runtime as get_retrieval_runtime
from ..schemas import KnowledgeDocumentRequest


def build_knowledge_router() -> APIRouter:
    retrieval = get_retrieval_runtime()
    indexer = retrieval.knowledge_indexer
    repository = retrieval.knowledge_repository
    retriever = retrieval.knowledge_retriever
    router = APIRouter(prefix="/v1/knowledge", tags=["knowledge"])

    @router.post("/documents", status_code=201)
    async def index_document(body: KnowledgeDocumentRequest):
        try:
            result = indexer.index_text(
                title=body.title,
                source_uri=body.source_uri,
                content=body.content,
                metadata=body.metadata,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {
            "document": asdict(result.document),
            "chunk_count": result.chunk_count,
            "unchanged": result.unchanged,
        }

    @router.get("/documents")
    async def list_documents():
        return {
            "documents": [asdict(item) for item in repository.list_documents()]
        }

    @router.delete("/documents/{document_id}")
    async def delete_document(document_id: str):
        try:
            document = repository.delete(document_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"document": asdict(document)}

    @router.get("/search")
    async def search_knowledge(q: str, limit: int | None = None):
        try:
            result = retriever.search(
                q,
                limit=max(1, min(limit, 20)) if limit is not None else None,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {
            "query": result.query,
            "context": result.context,
            "citations": [asdict(item) for item in result.citations],
        }

    return router
