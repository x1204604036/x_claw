"""Durable facts shared by conversations in the local single-user app."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import struct
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from x_claw.context.builder import terms
from x_claw.memory.jobs import JOB_SCHEMA


COMMON_TERMS = {"我喜", "喜欢", "什么", "我的", "我是", "请问", "一下", "怎么", "如何", "the", "is", "i", "my", "what", "like", "a", "to", "of", "in"}


def memory_terms(text: str) -> set[str]:
    return terms(text) - COMMON_TERMS


class LongTermMemoryStore:
    def __init__(self, path: Path):
        self.path = path.resolve()

    def _run(self, operation: Callable[[sqlite3.Connection], Any]) -> Any:
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            with db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA busy_timeout=5000")
                return operation(db)

    async def _call(self, operation: Callable[[sqlite3.Connection], Any]) -> Any:
        task = asyncio.create_task(asyncio.to_thread(self._run, operation))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    async def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        def init(db):
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS long_term_memories (
                id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, category TEXT NOT NULL,
                memory_key TEXT NOT NULL, content TEXT NOT NULL, source_turn_id TEXT,
                created_at REAL NOT NULL, updated_at REAL NOT NULL,
                UNIQUE(owner_id, category, memory_key)
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_long_term_owner ON long_term_memories(owner_id)")
            embedding_schema = """CREATE TABLE IF NOT EXISTS memory_embeddings (
                memory_id TEXT NOT NULL REFERENCES long_term_memories(id) ON DELETE CASCADE,
                memory_version INTEGER NOT NULL, model_id TEXT NOT NULL,
                dimension INTEGER NOT NULL, vector BLOB NOT NULL,
                PRIMARY KEY(memory_id,model_id)
            )"""
            db.execute(embedding_schema)
            db.execute("""CREATE TABLE IF NOT EXISTS embedding_retries (
                memory_id TEXT NOT NULL REFERENCES long_term_memories(id) ON DELETE CASCADE,
                model_id TEXT NOT NULL, memory_version INTEGER NOT NULL,
                attempts INTEGER NOT NULL, available_at REAL NOT NULL,
                PRIMARY KEY(memory_id,model_id)
            )""")
            embedding_pk = [row["name"] for row in db.execute("PRAGMA table_info(memory_embeddings)") if row["pk"]]
            if embedding_pk != ["memory_id", "model_id"]:
                db.execute("ALTER TABLE memory_embeddings RENAME TO memory_embeddings_old")
                db.execute(embedding_schema)
                db.execute("""INSERT INTO memory_embeddings (memory_id,memory_version,model_id,dimension,vector)
                    SELECT memory_id,memory_version,model_id,dimension,vector FROM memory_embeddings_old""")
                db.execute("DROP TABLE memory_embeddings_old")
            columns = {row[1] for row in db.execute("PRAGMA table_info(long_term_memories)")}
            for name, definition in {
                "version": "INTEGER NOT NULL DEFAULT 1", "manual": "INTEGER NOT NULL DEFAULT 0",
                "deleted": "INTEGER NOT NULL DEFAULT 0", "source_at": "REAL NOT NULL DEFAULT 0",
                "evidence": "TEXT NOT NULL DEFAULT ''", "scope": "TEXT NOT NULL DEFAULT 'personal'",
            }.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE long_term_memories ADD COLUMN {name} {definition}")
            if "manual" not in columns:
                db.execute("UPDATE long_term_memories SET manual=1 WHERE source_turn_id IS NULL")
            db.execute("UPDATE long_term_memories SET source_at=updated_at WHERE source_at=0")
            db.execute(JOB_SCHEMA)
            db.execute("CREATE INDEX IF NOT EXISTS idx_memory_jobs_ready ON memory_jobs(status,available_at,source_at)")
            from x_claw.memory.jobs import migrate_jobs
            migrate_jobs(db)
        await self._call(init)
        self.path.chmod(0o600)

    async def upsert(self, owner_id: str, category: str, key: str, content: str, source_turn_id: str | None = None, *, scope: str = "personal") -> dict[str, Any]:
        category, key, content = category.strip(), key.strip(), content.strip()
        if not owner_id or category not in {"fact", "preference", "goal"} or not key or len(key) > 100 or not content or len(content) > 2000 or scope not in {"personal", "project", "global"} or (scope == "global" and category != "preference"):
            raise ValueError("Memory owner, category, key and content are required; content must be at most 2000 characters")
        now = time.time()
        def save(db):
            db.execute("""INSERT INTO long_term_memories
                (id,owner_id,category,memory_key,content,source_turn_id,created_at,updated_at,manual,source_at,scope)
                VALUES (?,?,?,?,?,?,?,?,1,?,?)
                ON CONFLICT(owner_id, category, memory_key) DO UPDATE SET
                content=excluded.content, source_turn_id=excluded.source_turn_id, updated_at=excluded.updated_at,
                manual=1,deleted=0,evidence='',scope=excluded.scope,source_at=excluded.source_at,version=long_term_memories.version+1""",
                (str(uuid.uuid4()), owner_id, category, key, content, source_turn_id, now, now, now, scope))
            return dict(db.execute("SELECT * FROM long_term_memories WHERE owner_id=? AND category=? AND memory_key=?", (owner_id, category, key)).fetchone())
        return await self._call(save)

    async def list(self, owner_id: str, *, include_deleted: bool = False) -> list[dict[str, Any]]:
        return await self._call(lambda db: [dict(row) for row in db.execute(
            "SELECT * FROM long_term_memories WHERE owner_id=?" + ("" if include_deleted else " AND deleted=0") + " ORDER BY updated_at DESC", (owner_id,)).fetchall()])

    async def get(self, owner_id: str, memory_id: str) -> dict[str, Any] | None:
        def fetch(db):
            row = db.execute("SELECT * FROM long_term_memories WHERE owner_id=? AND id=? AND deleted=0", (owner_id, memory_id)).fetchone()
            return dict(row) if row else None
        return await self._call(fetch)

    async def update(self, owner_id: str, memory_id: str, content: str) -> dict[str, Any] | None:
        content = content.strip()
        if not content or len(content) > 2000:
            raise ValueError("Memory content must be 1 to 2000 characters")
        def save(db):
            db.execute("UPDATE long_term_memories SET content=?,updated_at=?,manual=1,evidence='',source_turn_id=NULL,version=version+1 WHERE owner_id=? AND id=? AND deleted=0", (content, time.time(), owner_id, memory_id))
            row = db.execute("SELECT * FROM long_term_memories WHERE owner_id=? AND id=? AND deleted=0", (owner_id, memory_id)).fetchone()
            return dict(row) if row else None
        return await self._call(save)

    async def delete(self, owner_id: str, memory_id: str) -> bool:
        def remove(db):
            changed = db.execute(
                "UPDATE long_term_memories SET deleted=1,manual=1,content='',evidence='',source_turn_id=NULL,version=version+1,updated_at=? WHERE owner_id=? AND id=? AND deleted=0", (time.time(), owner_id, memory_id)).rowcount > 0
            if changed:
                db.execute("DELETE FROM memory_embeddings WHERE memory_id=?", (memory_id,))
            return changed
        return await self._call(remove)

    async def next_unindexed(self, model_id: str) -> dict[str, Any] | None:
        def fetch(db):
            row = db.execute("""SELECT m.* FROM long_term_memories m
                LEFT JOIN memory_embeddings e ON e.memory_id=m.id AND e.model_id=?
                LEFT JOIN embedding_retries r ON r.memory_id=m.id AND r.model_id=? AND r.memory_version=m.version
                WHERE m.deleted=0 AND (e.memory_id IS NULL OR e.memory_version!=m.version)
                AND (r.available_at IS NULL OR r.available_at<=?)
                ORDER BY m.updated_at,m.id LIMIT 1""", (model_id, model_id, time.time())).fetchone()
            return dict(row) if row else None
        return await self._call(fetch)

    async def defer_embedding(self, memory_id: str, version: int, model_id: str) -> None:
        def defer(db):
            row = db.execute('SELECT attempts,memory_version FROM embedding_retries WHERE memory_id=? AND model_id=?',
                             (memory_id, model_id)).fetchone()
            attempts = row['attempts'] + 1 if row and row['memory_version'] == version else 1
            delay = min(3600, 10 * 2 ** min(attempts - 1, 9))
            db.execute('''INSERT INTO embedding_retries VALUES (?,?,?,?,?)
                ON CONFLICT(memory_id,model_id) DO UPDATE SET memory_version=excluded.memory_version,
                attempts=excluded.attempts,available_at=excluded.available_at''',
                (memory_id, model_id, version, attempts, time.time() + delay))
        await self._call(defer)

    async def save_embedding(self, memory_id: str, version: int, model_id: str, vector: list[float]) -> bool:
        packed = struct.pack(f"<{len(vector)}f", *vector)
        def save(db):
            row = db.execute("SELECT version,deleted FROM long_term_memories WHERE id=?", (memory_id,)).fetchone()
            if row is None or row["deleted"] or row["version"] != version:
                return False
            db.execute("""INSERT INTO memory_embeddings (memory_id,memory_version,model_id,dimension,vector)
                VALUES (?,?,?,?,?) ON CONFLICT(memory_id,model_id) DO UPDATE SET
                memory_version=excluded.memory_version,model_id=excluded.model_id,
                dimension=excluded.dimension,vector=excluded.vector""",
                (memory_id, version, model_id, len(vector), packed))
            db.execute('DELETE FROM embedding_retries WHERE memory_id=? AND model_id=?', (memory_id, model_id))
            return True
        return await self._call(save)

    async def indexed_vectors(self, owner_id: str, model_id: str) -> list[dict[str, Any]]:
        def fetch(db):
            return [dict(row) for row in db.execute("""SELECT m.id,e.dimension,e.vector FROM memory_embeddings e
                JOIN long_term_memories m ON m.id=e.memory_id
                WHERE m.owner_id=? AND m.deleted=0 AND e.memory_version=m.version AND e.model_id=?""",
                (owner_id, model_id))]
        return await self._call(fetch)

    async def apply_candidates(self, owner_id: str, candidates: list[dict[str, Any]], turn_id: str, source_at: float, *, job: dict | None = None, diagnostics: dict[str, Any] | None = None) -> dict[str, Any]:
        """Validate and commit an entire extraction atomically, optionally with its lease."""
        now = time.time()
        def apply(db):
            db.execute("BEGIN IMMEDIATE")
            counts = dict.fromkeys(("created", "updated", "unchanged", "stale", "protected", "invalid"), 0)
            if job and not db.execute("SELECT 1 FROM memory_jobs WHERE id=? AND claim_token=? AND status='running' AND lease_until>?",
                                      (job["id"], job["claim_token"], now)).fetchone():
                return {"lease_lost": 1}
            for item in candidates:
                category, key, content = (item.get(field, "") for field in ("category", "key", "content"))
                evidence, scope = item.get("evidence", ""), item.get("scope", "personal")
                if (not isinstance(category, str) or category not in {"fact", "preference", "goal"} or not isinstance(key, str) or not 1 <= len(key) <= 100
                        or not isinstance(content, str) or not 1 <= len(content) <= 2000
                        or not isinstance(evidence, str) or not evidence or not isinstance(scope, str) or scope not in {"personal", "project", "global"}
                        or (scope == "global" and category != "preference")
                        or (job and evidence not in job["user_text"])):
                    counts["invalid"] += 1
                    continue
                target = item.get("target_memory_id")
                row = db.execute("SELECT * FROM long_term_memories WHERE owner_id=? AND " + ("id=?" if target else "category=? AND memory_key=?"),
                                 (owner_id, target) if target else (owner_id, category, key)).fetchone()
                if target and row is None:
                    counts["stale"] += 1
                    continue
                if row:
                    if row["deleted"] or row["manual"]:
                        counts["protected"] += 1
                        continue
                    if source_at < row["source_at"] or (target and item.get("expected_version") != row["version"]):
                        counts["stale"] += 1
                        continue
                    same = row["content"] == content and row["scope"] == scope
                    db.execute("UPDATE long_term_memories SET content=?,scope=?,evidence=?,source_turn_id=?,source_at=?,version=version+1,updated_at=? WHERE id=?",
                               (content, scope, evidence, turn_id, source_at, row["updated_at"] if same else now, row["id"]))
                    counts["unchanged" if same else "updated"] += 1
                else:
                    db.execute("""INSERT INTO long_term_memories
                        (id,owner_id,category,memory_key,content,source_turn_id,created_at,updated_at,source_at,evidence,scope)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                               (str(uuid.uuid4()), owner_id, category, key, content, turn_id, now, now, source_at, evidence, scope))
                    counts["created"] += 1
            if job:
                if diagnostics:
                    counts["extraction"] = diagnostics
                db.execute("UPDATE memory_jobs SET status='succeeded',result_json=?,error=NULL,lease_until=NULL,finished_at=? WHERE id=? AND claim_token=?",
                           (json.dumps(counts), now, job["id"], job["claim_token"]))
            return counts
        return await self._call(apply)

    async def search(self, owner_id: str, query: str, limit: int = 4) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        query_terms = memory_terms(query)
        memories = await self.list(owner_id)
        ranked = []
        for memory in memories:
            found = memory_terms(memory["memory_key"] + " " + memory["content"])
            overlap = len(query_terms & found) / len(query_terms) if query_terms else 0
            if overlap >= 0.15 or memory["scope"] == "global":
                memory["relevance"] = overlap
                memory["priority"] = max(overlap, 0.75 if memory["scope"] == "global" else 0)
                ranked.append((memory["priority"], memory["updated_at"], memory))
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        result, global_count = [], 0
        for _, _, memory in ranked:
            if memory["scope"] == "global":
                if global_count >= 2:
                    continue
                global_count += 1
            result.append(memory)
            if len(result) >= limit:
                break
        return result
