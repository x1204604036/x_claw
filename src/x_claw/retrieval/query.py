from __future__ import annotations

from dataclasses import replace

from ..config import RetrievalConfig
from .embedding import FeatureHashEmbedder, cosine, terms
from .models import Citation, RetrievalResult
from .repository import KnowledgeRepository


class KnowledgeRetriever:
    def __init__(
        self,
        repository: KnowledgeRepository,
        embedder: FeatureHashEmbedder,
        config: RetrievalConfig,
    ) -> None:
        self.repository = repository
        self.embedder = embedder
        self.config = config

    def search(self, query: str, *, limit: int | None = None) -> RetrievalResult:
        query = query.strip()
        if not query:
            raise ValueError("knowledge query 不能为空")
        query_terms = terms(query)
        query_embedding = self.embedder.embed(query)
        ranked = []
        for chunk, document in self.repository.searchable_chunks():
            chunk_terms = terms(chunk.content)
            keyword = len(query_terms & chunk_terms) / max(1, len(query_terms))
            vector = max(0.0, cosine(query_embedding, chunk.embedding))
            title_match = len(query_terms & terms(document.title)) / max(
                1,
                len(query_terms),
            )
            phrase_boost = 0.08 if query.lower() in chunk.content.lower() else 0.0
            score = (
                self.config.keyword_weight * keyword
                + self.config.vector_weight * vector
                + 0.1 * title_match
                + phrase_boost
            ) / (self.config.keyword_weight + self.config.vector_weight + 0.1)
            if score >= self.config.min_score:
                ranked.append((score, keyword, vector, chunk, document))
        ranked.sort(key=lambda item: item[0], reverse=True)
        selected = []
        per_document: dict[str, int] = {}
        for item in ranked:
            document_id = item[3].document_id
            if per_document.get(document_id, 0) >= 2:
                continue
            selected.append(item)
            per_document[document_id] = per_document.get(document_id, 0) + 1
            if len(selected) >= (limit or self.config.top_k):
                break
        citations = [
            Citation(
                citation_id=f"K{index}",
                document_id=document.id,
                chunk_id=chunk.id,
                title=document.title,
                source_uri=document.source_uri,
                snippet=chunk.content,
                score=round(score, 4),
                keyword_score=round(keyword, 4),
                vector_score=round(vector, 4),
            )
            for index, (score, keyword, vector, chunk, document) in enumerate(selected, 1)
        ]
        packed: list[str] = []
        used = 0
        bounded_citations: list[Citation] = []
        for citation in citations:
            prefix = f"[{citation.citation_id}] {citation.title} ({citation.source_uri})\n"
            separator_chars = 2 if packed else 0
            remaining = (
                self.config.max_context_chars
                - used
                - separator_chars
                - len(prefix)
            )
            if remaining <= 0:
                break
            snippet = citation.snippet[:remaining]
            block = prefix + snippet
            packed.append(block)
            used += separator_chars + len(block)
            bounded_citations.append(replace(citation, snippet=snippet))
        self.repository.record_query(
            query,
            [(item.chunk_id, item.score) for item in bounded_citations],
        )
        return RetrievalResult(query, "\n\n".join(packed), tuple(bounded_citations))
