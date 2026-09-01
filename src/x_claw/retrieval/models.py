from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class KnowledgeDocument:
    id: str
    title: str
    source_uri: str
    content_hash: str
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""


@dataclass(frozen=True, slots=True)
class KnowledgeChunk:
    id: str
    document_id: str
    ordinal: int
    content: str
    embedding: tuple[float, ...]
    embedding_model: str


@dataclass(frozen=True, slots=True)
class Citation:
    citation_id: str
    document_id: str
    chunk_id: str
    title: str
    source_uri: str
    snippet: str
    score: float
    keyword_score: float
    vector_score: float


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    query: str
    context: str
    citations: tuple[Citation, ...]


@dataclass(frozen=True, slots=True)
class IndexingResult:
    document: KnowledgeDocument
    chunk_count: int
    unchanged: bool
