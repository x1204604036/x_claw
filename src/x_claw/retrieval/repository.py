from __future__ import annotations

import json
import uuid
from typing import Any

from ..storage.database import Database
from ..storage.time import utc_now
from .models import KnowledgeChunk, KnowledgeDocument


class KnowledgeRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def find_by_source(self, source_uri: str) -> KnowledgeDocument | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM knowledge_documents WHERE source_uri = ?",
                (source_uri,),
            ).fetchone()
        return _document(row) if row else None

    def replace(
        self,
        *,
        document_id: str | None,
        title: str,
        source_uri: str,
        content_hash: str,
        metadata: dict[str, Any],
        chunks: list[tuple[str, tuple[float, ...], str]],
    ) -> KnowledgeDocument:
        now = utc_now()
        document_id = document_id or uuid.uuid4().hex
        with self.database.connect() as connection:
            existing = connection.execute(
                "SELECT created_at FROM knowledge_documents WHERE id = ?",
                (document_id,),
            ).fetchone()
            created_at = existing["created_at"] if existing else now
            connection.execute(
                """
                INSERT INTO knowledge_documents(
                    id, title, source_uri, content_hash, metadata_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    source_uri = excluded.source_uri,
                    content_hash = excluded.content_hash,
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at
                """,
                (
                    document_id,
                    title,
                    source_uri,
                    content_hash,
                    json.dumps(metadata, ensure_ascii=False),
                    created_at,
                    now,
                ),
            )
            connection.execute(
                "DELETE FROM knowledge_chunks WHERE document_id = ?",
                (document_id,),
            )
            connection.executemany(
                """
                INSERT INTO knowledge_chunks(
                    id, document_id, ordinal, content, embedding_json,
                    embedding_model, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        uuid.uuid4().hex,
                        document_id,
                        ordinal,
                        content,
                        json.dumps(embedding),
                        model,
                        now,
                    )
                    for ordinal, (content, embedding, model) in enumerate(chunks)
                ],
            )
            row = connection.execute(
                "SELECT * FROM knowledge_documents WHERE id = ?",
                (document_id,),
            ).fetchone()
        return _document(row)

    def list_documents(self) -> list[KnowledgeDocument]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM knowledge_documents ORDER BY updated_at DESC"
            ).fetchall()
        return [_document(row) for row in rows]

    def chunks(self) -> list[KnowledgeChunk]:
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM knowledge_chunks ORDER BY document_id, ordinal"
            ).fetchall()
        return [_chunk(row) for row in rows]

    def searchable_chunks(self) -> list[tuple[KnowledgeChunk, KnowledgeDocument]]:
        documents = {item.id: item for item in self.list_documents()}
        return [(chunk, documents[chunk.document_id]) for chunk in self.chunks()]

    def delete(self, document_id: str) -> KnowledgeDocument:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM knowledge_documents WHERE id = ?",
                (document_id,),
            ).fetchone()
            if not row:
                raise KeyError(f"知识文档不存在: {document_id}")
            connection.execute(
                "DELETE FROM knowledge_documents WHERE id = ?",
                (document_id,),
            )
        return _document(row)

    def record_query(self, query: str, citations: list[tuple[str, float]]) -> None:
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO knowledge_queries(id, query, results_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (uuid.uuid4().hex, query, json.dumps(citations), utc_now()),
            )


def _document(row) -> KnowledgeDocument:
    return KnowledgeDocument(
        id=row["id"],
        title=row["title"],
        source_uri=row["source_uri"],
        content_hash=row["content_hash"],
        metadata=json.loads(row["metadata_json"] or "{}"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _chunk(row) -> KnowledgeChunk:
    return KnowledgeChunk(
        id=row["id"],
        document_id=row["document_id"],
        ordinal=int(row["ordinal"]),
        content=row["content"],
        embedding=tuple(json.loads(row["embedding_json"])),
        embedding_model=row["embedding_model"],
    )
