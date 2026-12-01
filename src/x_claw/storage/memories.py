from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .database import Database
from .time import beijing_now, utc_now


@dataclass(frozen=True, slots=True)
class MemorySearchResult:
    id: str
    kind: str
    content: str
    importance: float
    score: float
    keyword_score: float
    vector_score: float
    recency_score: float
    importance_score: float
    source_session_id: str | None
    source_run_id: str | None


class MemoryStore:
    def __init__(
        self,
        database: Database,
        *,
        keyword_weight: float = 0.35,
        vector_weight: float = 0.35,
        importance_weight: float = 0.20,
        recency_weight: float = 0.10,
        recency_half_life_days: float = 30.0,
        min_score: float = 0.20,
        min_relevance: float = 0.15,
        embedding_dimensions: int = 256,
    ) -> None:
        self.database = database
        self.keyword_weight = keyword_weight
        self.vector_weight = vector_weight
        self.importance_weight = importance_weight
        self.recency_weight = recency_weight
        self.recency_half_life_days = recency_half_life_days
        self.min_score = min_score
        self.min_relevance = min_relevance
        self.embedding_dimensions = embedding_dimensions

    def search_profile(self) -> dict[str, Any]:
        return {
            "method": "hybrid-v1",
            "embedding_model": f"feature-hash-v1:{self.embedding_dimensions}",
            "weights": {
                "keyword": self.keyword_weight,
                "vector": self.vector_weight,
                "importance": self.importance_weight,
                "recency": self.recency_weight,
            },
            "recency_half_life_days": self.recency_half_life_days,
            "min_score": self.min_score,
            "min_relevance": self.min_relevance,
        }

    def add_candidate(
        self,
        *,
        session_id: str,
        run_id: str,
        source_message_id: int | None,
        kind: str,
        content: str,
        importance: float,
        scope: str = "shared",
    ) -> dict[str, Any] | None:
        _validate_scope(scope, session_id=session_id)
        normalized = normalize_memory(content)
        storage_key = (
            normalized
            if scope == "shared"
            else f"session:{session_id}:{normalized}"
        )
        candidate_id = uuid.uuid4().hex
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            if connection.execute('SELECT 1 FROM memories WHERE normalized_content = ? AND deleted_at IS NULL', (storage_key,)).fetchone():
                return None
            # Preserve the reviewed rows and their foreign keys while freeing the
            # legacy unique key. A new statement always requires fresh approval.
            connection.execute("UPDATE memory_candidates SET normalized_content = 'archived:' || id || ':' || normalized_content WHERE normalized_content = ? AND status != 'pending'", (storage_key,))
            connection.execute("UPDATE memories SET normalized_content = 'archived:' || id || ':' || normalized_content WHERE normalized_content = ? AND deleted_at IS NOT NULL", (storage_key,))
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO memory_candidates(
                    id, session_id, run_id, source_message_id, kind, content,
                    normalized_content, importance, scope, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    candidate_id,
                    session_id,
                    run_id,
                    source_message_id,
                    kind,
                    content,
                    storage_key,
                    max(0.0, min(1.0, importance)),
                    scope,
                    utc_now(),
                ),
            )
            if cursor.rowcount == 0:
                return None
            row = connection.execute(
                "SELECT * FROM memory_candidates WHERE id = ?",
                (candidate_id,),
            ).fetchone()
        return dict(row)

    def pending(
        self,
        *,
        scope: str | None = None,
        session_id: str | None = None,
    ) -> list[dict[str, Any]]:
        where, values = _scope_filter(
            "status = 'pending'",
            scope=scope,
            session_id=session_id,
            session_column="session_id",
        )
        with self.database.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM memory_candidates
                WHERE {where}
                ORDER BY importance DESC, created_at
                """,
                values,
            ).fetchall()
        return [dict(row) for row in rows]

    def approve(self, candidate_id: str) -> dict[str, Any]:
        now = utc_now()
        with self.database.connect() as connection:
            candidate = connection.execute(
                "SELECT * FROM memory_candidates WHERE id = ?",
                (candidate_id,),
            ).fetchone()
            if not candidate:
                raise KeyError(f"候选记忆不存在: {candidate_id}")
            if candidate["status"] != "pending":
                raise ValueError(f"候选记忆状态不是 pending: {candidate['status']}")
            memory_id = uuid.uuid4().hex
            embedding = _embedding(
                candidate["content"],
                dimensions=self.embedding_dimensions,
            )
            connection.execute(
                """
                INSERT INTO memories(
                    id, candidate_id, kind, content, normalized_content,
                    importance, scope, source_session_id, source_run_id,
                    source_message_id, created_at, embedding_json, embedding_model
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    memory_id,
                    candidate_id,
                    candidate["kind"],
                    candidate["content"],
                    candidate["normalized_content"],
                    candidate["importance"],
                    candidate["scope"],
                    candidate["session_id"],
                    candidate["run_id"],
                    candidate["source_message_id"],
                    now,
                    json.dumps(embedding),
                    f"feature-hash-v1:{self.embedding_dimensions}",
                ),
            )
            connection.execute(
                """
                UPDATE memory_candidates
                SET status = 'approved', reviewed_at = ?
                WHERE id = ?
                """,
                (now, candidate_id),
            )
            memory = connection.execute(
                "SELECT * FROM memories WHERE id = ?",
                (memory_id,),
            ).fetchone()
        result = dict(memory)
        result.pop("embedding_json", None)
        return result

    def reject(self, candidate_id: str) -> dict[str, Any]:
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE memory_candidates
                SET status = 'rejected', reviewed_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (utc_now(), candidate_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"待确认候选记忆不存在: {candidate_id}")
            row = connection.execute(
                "SELECT * FROM memory_candidates WHERE id = ?",
                (candidate_id,),
            ).fetchone()
        return dict(row)

    def list(
        self,
        *,
        scope: str | None = None,
        session_id: str | None = None,
    ) -> list[dict[str, Any]]:
        rows = self._active_rows(scope=scope, session_id=session_id)
        for row in rows:
            row.pop("embedding_json", None)
        return rows

    def _active_rows(
        self,
        *,
        scope: str | None = None,
        session_id: str | None = None,
    ) -> list[dict[str, Any]]:
        where, values = _scope_filter(
            "deleted_at IS NULL",
            scope=scope,
            session_id=session_id,
            session_column="source_session_id",
        )
        with self.database.connect() as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM memories
                WHERE {where}
                ORDER BY importance DESC, created_at DESC
                """,
                values,
            ).fetchall()
        return [dict(row) for row in rows]

    def forget(self, memory_id: str) -> dict[str, Any]:
        now = utc_now()
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE memories SET deleted_at = ?
                WHERE id = ? AND deleted_at IS NULL
                """,
                (now, memory_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"有效记忆不存在: {memory_id}")
            row = connection.execute(
                "SELECT * FROM memories WHERE id = ?",
                (memory_id,),
            ).fetchone()
        return dict(row)

    def search(
        self,
        query: str,
        *,
        limit: int = 5,
        scope: str = "shared",
        session_id: str | None = None,
    ) -> list[MemorySearchResult]:
        _validate_scope(scope, session_id=session_id)
        query_terms = _terms(query)
        query_embedding = _embedding(query, dimensions=self.embedding_dimensions)
        results: list[MemorySearchResult] = []
        for row in self._active_rows(scope=scope, session_id=session_id):
            memory_terms = _terms(row["content"])
            keyword_score = _keyword_score(query_terms, memory_terms)
            memory_embedding = self._row_embedding(row)
            vector_score = max(0.0, _cosine(query_embedding, memory_embedding))
            if max(keyword_score, vector_score) < self.min_relevance:
                continue
            importance_score = float(row["importance"])
            recency_score = _recency_score(
                row["last_used_at"] or row["created_at"],
                half_life_days=self.recency_half_life_days,
            )
            score = (
                self.keyword_weight * keyword_score
                + self.vector_weight * vector_score
                + self.importance_weight * importance_score
                + self.recency_weight * recency_score
            ) / (
                self.keyword_weight
                + self.vector_weight
                + self.importance_weight
                + self.recency_weight
            )
            if score < self.min_score:
                continue
            results.append(
                MemorySearchResult(
                    id=row["id"],
                    kind=row["kind"],
                    content=row["content"],
                    importance=float(row["importance"]),
                    score=round(score, 4),
                    keyword_score=round(keyword_score, 4),
                    vector_score=round(vector_score, 4),
                    recency_score=round(recency_score, 4),
                    importance_score=round(importance_score, 4),
                    source_session_id=row["source_session_id"],
                    source_run_id=row["source_run_id"],
                )
            )
        return sorted(results, key=lambda item: item.score, reverse=True)[:limit]

    def _row_embedding(self, row: dict[str, Any]) -> list[float]:
        raw = row.get("embedding_json")
        model = row.get("embedding_model")
        expected_model = f"feature-hash-v1:{self.embedding_dimensions}"
        if raw and model == expected_model:
            try:
                embedding = json.loads(raw)
                if len(embedding) == self.embedding_dimensions:
                    return [float(value) for value in embedding]
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
        embedding = _embedding(row["content"], dimensions=self.embedding_dimensions)
        with self.database.connect() as connection:
            connection.execute(
                """
                UPDATE memories SET embedding_json = ?, embedding_model = ?
                WHERE id = ?
                """,
                (json.dumps(embedding), expected_model, row["id"]),
            )
        return embedding

    def record_usage(self, result: MemorySearchResult, run_id: str, query: str) -> None:
        now = utc_now()
        with self.database.connect() as connection:
            connection.execute(
                """
                INSERT INTO memory_usage(memory_id, run_id, query, score, used_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (result.id, run_id, query, result.score, now),
            )
            connection.execute(
                "UPDATE memories SET last_used_at = ? WHERE id = ?",
                (now, result.id),
            )


def create_memory_store(config, database: Database) -> MemoryStore:
    return MemoryStore(
        database,
        keyword_weight=config.memory_keyword_weight,
        vector_weight=config.memory_vector_weight,
        importance_weight=config.memory_importance_weight,
        recency_weight=config.memory_recency_weight,
        recency_half_life_days=config.memory_recency_half_life_days,
        min_score=config.memory_min_score,
        min_relevance=config.memory_min_relevance,
        embedding_dimensions=config.memory_embedding_dimensions,
    )


def normalize_memory(content: str) -> str:
    return re.sub(r"\s+", " ", content.strip().lower())


def _validate_scope(scope: str, *, session_id: str | None) -> None:
    if scope not in {"shared", "session"}:
        raise ValueError("Memory scope 必须是 shared 或 session")
    if scope == "session" and not session_id:
        raise ValueError("session Memory 必须提供 session_id")


def _scope_filter(
    base: str,
    *,
    scope: str | None,
    session_id: str | None,
    session_column: str,
) -> tuple[str, list[str]]:
    clauses = [base]
    values: list[str] = []
    if scope is not None:
        _validate_scope(scope, session_id=session_id)
        clauses.append("scope = ?")
        values.append(scope)
    if session_id is not None:
        clauses.append(f"{session_column} = ?")
        values.append(session_id)
    return " AND ".join(clauses), values


def _terms(text: str) -> set[str]:
    lowered = text.lower()
    words = set(re.findall(r"[a-z0-9_+#.-]+", lowered))
    chinese = "".join(re.findall(r"[\u4e00-\u9fff]", lowered))
    words.update(chinese)
    words.update(chinese[index : index + 2] for index in range(max(0, len(chinese) - 1)))
    return {term for term in words if term}


def _keyword_score(query_terms: set[str], memory_terms: set[str]) -> float:
    if not query_terms or not memory_terms:
        return 0.0
    intersection = len(query_terms & memory_terms)
    recall = intersection / len(query_terms)
    jaccard = intersection / len(query_terms | memory_terms)
    return 0.7 * recall + 0.3 * jaccard


def _embedding(text: str, *, dimensions: int) -> list[float]:
    vector = [0.0] * dimensions
    normalized = normalize_memory(text)
    features = [*_terms(normalized)]
    compact = re.sub(r"\s+", "", normalized)
    features.extend(
        compact[index : index + 3]
        for index in range(max(0, len(compact) - 2))
    )
    for feature in features:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        index = value % dimensions
        vector[index] += -1.0 if value & 1 else 1.0
    norm = math.sqrt(sum(value * value for value in vector))
    if norm:
        return [value / norm for value in vector]
    return vector


def _cosine(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=False))


def _recency_score(timestamp: str, *, half_life_days: float) -> float:
    created_at = datetime.fromisoformat(timestamp)
    now = beijing_now()
    if created_at.tzinfo is None:
        created_at = created_at.astimezone()
    age_days = max(0.0, (now - created_at).total_seconds() / 86_400)
    return math.exp(-math.log(2) * age_days / max(0.001, half_life_days))
