from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

from .database import Database
from .time import utc_now


@dataclass(frozen=True, slots=True)
class MemorySearchResult:
    id: str
    kind: str
    content: str
    importance: float
    score: float
    source_session_id: str | None
    source_run_id: str | None


class MemoryStore:
    def __init__(self, database: Database) -> None:
        self.database = database

    def add_candidate(
        self,
        *,
        session_id: str,
        run_id: str,
        source_message_id: int | None,
        kind: str,
        content: str,
        importance: float,
    ) -> dict[str, Any] | None:
        normalized = normalize_memory(content)
        candidate_id = uuid.uuid4().hex
        with self.database.connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO memory_candidates(
                    id, session_id, run_id, source_message_id, kind, content,
                    normalized_content, importance, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    candidate_id,
                    session_id,
                    run_id,
                    source_message_id,
                    kind,
                    content,
                    normalized,
                    max(0.0, min(1.0, importance)),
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

    def pending(self) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM memory_candidates
                WHERE status = 'pending'
                ORDER BY importance DESC, created_at
                """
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
            connection.execute(
                """
                INSERT INTO memories(
                    id, candidate_id, kind, content, normalized_content,
                    importance, source_session_id, source_run_id,
                    source_message_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    memory_id,
                    candidate_id,
                    candidate["kind"],
                    candidate["content"],
                    candidate["normalized_content"],
                    candidate["importance"],
                    candidate["session_id"],
                    candidate["run_id"],
                    candidate["source_message_id"],
                    now,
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
        return dict(memory)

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

    def list(self) -> list[dict[str, Any]]:
        with self.database.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM memories
                WHERE deleted_at IS NULL
                ORDER BY importance DESC, created_at DESC
                """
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

    def search(self, query: str, *, limit: int = 5) -> list[MemorySearchResult]:
        query_terms = _terms(query)
        results: list[MemorySearchResult] = []
        for row in self.list():
            memory_terms = _terms(row["content"])
            overlap = len(query_terms & memory_terms) / max(1, len(query_terms))
            kind_boost = 0.20 if row["kind"] == "preference" else 0.10
            score = 0.55 * overlap + 0.30 * float(row["importance"]) + kind_boost
            if score < 0.25:
                continue
            results.append(
                MemorySearchResult(
                    id=row["id"],
                    kind=row["kind"],
                    content=row["content"],
                    importance=float(row["importance"]),
                    score=round(score, 4),
                    source_session_id=row["source_session_id"],
                    source_run_id=row["source_run_id"],
                )
            )
        return sorted(results, key=lambda item: item.score, reverse=True)[:limit]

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


def normalize_memory(content: str) -> str:
    return re.sub(r"\s+", " ", content.strip().lower())


def _terms(text: str) -> set[str]:
    lowered = text.lower()
    words = set(re.findall(r"[a-z0-9_+#.-]+", lowered))
    chinese = "".join(re.findall(r"[\u4e00-\u9fff]", lowered))
    words.update(chinese)
    words.update(chinese[index : index + 2] for index in range(max(0, len(chinese) - 1)))
    return {term for term in words if term}
