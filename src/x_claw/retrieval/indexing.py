from __future__ import annotations

import hashlib
from typing import Any

from .embedding import FeatureHashEmbedder
from .models import IndexingResult
from .repository import KnowledgeRepository
from .splitter import TextSplitter


class KnowledgeIndexer:
    def __init__(
        self,
        repository: KnowledgeRepository,
        splitter: TextSplitter,
        embedder: FeatureHashEmbedder,
    ) -> None:
        self.repository = repository
        self.splitter = splitter
        self.embedder = embedder

    def index_text(
        self,
        *,
        title: str,
        content: str,
        source_uri: str,
        metadata: dict[str, Any] | None = None,
    ) -> IndexingResult:
        title, source_uri, content = title.strip(), source_uri.strip(), content.strip()
        if not title or not source_uri or not content:
            raise ValueError("title、source_uri 和 content 不能为空")
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        existing = self.repository.find_by_source(source_uri)
        if existing and existing.content_hash == content_hash:
            return IndexingResult(
                existing,
                sum(
                    1
                    for chunk in self.repository.chunks()
                    if chunk.document_id == existing.id
                ),
                True,
            )
        parts = self.splitter.split(content)
        document = self.repository.replace(
            document_id=existing.id if existing else None,
            title=title,
            source_uri=source_uri,
            content_hash=content_hash,
            metadata=metadata or {},
            chunks=[(part, self.embedder.embed(part), self.embedder.model) for part in parts],
        )
        return IndexingResult(document, len(parts), False)
