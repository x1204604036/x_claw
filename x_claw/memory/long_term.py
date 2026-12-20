"""Durable facts shared by conversations in the local single-user app."""
import asyncio
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from x_claw.context.builder import terms


class LongTermMemoryStore:
    def __init__(self, path: Path):
        self.path = path.resolve()

    def _run(self, operation: Callable[[sqlite3.Connection], Any]) -> Any:
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            with db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA busy_timeout=5000")
                return operation(db)

    async def _call(self, operation: Callable[[sqlite3.Connection], Any]) -> Any:
        return await asyncio.to_thread(self._run, operation)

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
        await self._call(init)
        self.path.chmod(0o600)

    async def upsert(self, owner_id: str, category: str, key: str, content: str, source_turn_id: str | None = None) -> dict[str, Any]:
        category, key, content = category.strip(), key.strip(), content.strip()
        if not owner_id or not category or not key or not content or len(content) > 2000:
            raise ValueError("Memory owner, category, key and content are required; content must be at most 2000 characters")
        now = time.time()
        def save(db):
            db.execute("""INSERT INTO long_term_memories VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(owner_id, category, memory_key) DO UPDATE SET
                content=excluded.content, source_turn_id=excluded.source_turn_id, updated_at=excluded.updated_at""",
                (str(uuid.uuid4()), owner_id, category, key, content, source_turn_id, now, now))
            return dict(db.execute("SELECT * FROM long_term_memories WHERE owner_id=? AND category=? AND memory_key=?", (owner_id, category, key)).fetchone())
        return await self._call(save)

    async def list(self, owner_id: str) -> list[dict[str, Any]]:
        return await self._call(lambda db: [dict(row) for row in db.execute(
            "SELECT * FROM long_term_memories WHERE owner_id=? ORDER BY updated_at DESC", (owner_id,)).fetchall()])

    async def get(self, owner_id: str, memory_id: str) -> dict[str, Any] | None:
        def fetch(db):
            row = db.execute("SELECT * FROM long_term_memories WHERE owner_id=? AND id=?", (owner_id, memory_id)).fetchone()
            return dict(row) if row else None
        return await self._call(fetch)

    async def update(self, owner_id: str, memory_id: str, content: str) -> dict[str, Any] | None:
        content = content.strip()
        if not content or len(content) > 2000:
            raise ValueError("Memory content must be 1 to 2000 characters")
        def save(db):
            db.execute("UPDATE long_term_memories SET content=?,updated_at=? WHERE owner_id=? AND id=?", (content, time.time(), owner_id, memory_id))
            row = db.execute("SELECT * FROM long_term_memories WHERE owner_id=? AND id=?", (owner_id, memory_id)).fetchone()
            return dict(row) if row else None
        return await self._call(save)

    async def delete(self, owner_id: str, memory_id: str) -> bool:
        return await self._call(lambda db: db.execute(
            "DELETE FROM long_term_memories WHERE owner_id=? AND id=?", (owner_id, memory_id)).rowcount > 0)

    async def search(self, owner_id: str, query: str, limit: int = 4) -> list[dict[str, Any]]:
        query_terms = terms(query)
        if not query_terms:
            return []
        memories = await self.list(owner_id)
        ranked = []
        for memory in memories:
            found = terms(memory["memory_key"] + " " + memory["content"])
            overlap = len(query_terms & found) / len(query_terms)
            if overlap > 0:
                ranked.append((overlap, memory["updated_at"], memory))
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [memory for _, _, memory in ranked[:limit]]
