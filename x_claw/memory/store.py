"""SQLite storage for completed turns, request idempotency and traces."""
import asyncio
import json
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable


class SessionStore:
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
        return await asyncio.to_thread(self._run, operation)

    async def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        def init(db):
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, created_at REAL NOT NULL,
                    last_active_at REAL NOT NULL, next_seq INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS chat_requests (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    client_message_id TEXT NOT NULL, status TEXT NOT NULL,
                    side_effect_started INTEGER NOT NULL DEFAULT 0,
                    response_json TEXT, error TEXT, created_at REAL NOT NULL,
                    UNIQUE(session_id, client_message_id)
                );
                CREATE TABLE IF NOT EXISTS turns (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    seq INTEGER NOT NULL, client_message_id TEXT NOT NULL,
                    user_text TEXT NOT NULL, assistant_text TEXT NOT NULL,
                    model TEXT NOT NULL, created_at REAL NOT NULL,
                    UNIQUE(session_id, seq), UNIQUE(session_id, client_message_id)
                );
                CREATE TABLE IF NOT EXISTS summaries (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    start_seq INTEGER NOT NULL, end_seq INTEGER NOT NULL, source_hash TEXT NOT NULL,
                    content TEXT NOT NULL, created_at REAL NOT NULL,
                    UNIQUE(session_id, start_seq, end_seq, source_hash)
                );
                CREATE TABLE IF NOT EXISTS trace_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    chat_request_id TEXT NOT NULL, step INTEGER NOT NULL,
                    event_type TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id, seq);
                CREATE INDEX IF NOT EXISTS idx_trace_session ON trace_events(session_id, chat_request_id);
            """)
        await self._call(init)
        self.path.chmod(0o600)

    async def create_session(self) -> dict[str, Any]:
        now = time.time()
        session_id = str(uuid.uuid4())
        await self._call(lambda db: db.execute("INSERT INTO sessions VALUES (?, ?, ?, 1)", (session_id, now, now)))
        return {"session_id": session_id, "created_at": now, "last_active_at": now}

    async def get_session(self, session_id: str) -> dict[str, Any] | None:
        def get(db):
            row = db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
            return dict(row) if row else None
        return await self._call(get)

    async def turns(self, session_id: str, limit: int | None = None) -> list[dict[str, Any]]:
        def get(db):
            if limit is None:
                rows = db.execute("SELECT * FROM turns WHERE session_id=? ORDER BY seq", (session_id,)).fetchall()
            else:
                rows = db.execute("SELECT * FROM turns WHERE session_id=? ORDER BY seq DESC LIMIT ?", (session_id, limit)).fetchall()[::-1]
            return [dict(row) for row in rows]
        return await self._call(get)

    async def begin_request(self, session_id: str, client_message_id: str) -> dict[str, Any]:
        def begin(db):
            row = db.execute("SELECT * FROM chat_requests WHERE session_id=? AND client_message_id=?", (session_id, client_message_id)).fetchone()
            if row:
                return dict(row)
            request_id = str(uuid.uuid4())
            db.execute("INSERT INTO chat_requests (id,session_id,client_message_id,status,created_at) VALUES (?,?,?,?,?)", (request_id, session_id, client_message_id, "running", time.time()))
            return {"id": request_id, "status": "new"}
        return await self._call(begin)

    async def mark_side_effect(self, request_id: str) -> None:
        await self._call(lambda db: db.execute("UPDATE chat_requests SET side_effect_started=1 WHERE id=?", (request_id,)))

    async def complete(self, session_id: str, request_id: str, client_message_id: str, user_text: str, model: str, result: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        turn_id = str(uuid.uuid4())
        def commit(db):
            row = db.execute("SELECT next_seq FROM sessions WHERE id=?", (session_id,)).fetchone()
            if row is None:
                raise KeyError("session not found")
            db.execute("INSERT INTO turns VALUES (?,?,?,?,?,?,?,?)", (turn_id, session_id, row["next_seq"], client_message_id, user_text, result["content"], model, now))
            db.execute("UPDATE sessions SET next_seq=next_seq+1,last_active_at=? WHERE id=?", (now, session_id))
            response = {"session_id": session_id, "turn_id": turn_id, "model": model, **result}
            db.execute("UPDATE chat_requests SET status='succeeded',response_json=? WHERE id=?", (json.dumps(response, ensure_ascii=False), request_id))
            return response
        return await self._call(commit)

    async def fail(self, request_id: str, error: str) -> None:
        await self._call(lambda db: db.execute("UPDATE chat_requests SET status='failed',error=? WHERE id=?", (error, request_id)))

    async def trace(self, session_id: str, request_id: str, step: int, event: str, payload: Any) -> None:
        await self._call(lambda db: db.execute("INSERT INTO trace_events (session_id,chat_request_id,step,event_type,payload,created_at) VALUES (?,?,?,?,?,?)", (session_id, request_id, step, event, json.dumps(payload, ensure_ascii=False), time.time())))

    async def get_summary(self, session_id: str, start: int, end: int, source_hash: str) -> str | None:
        def get(db):
            row = db.execute("SELECT content FROM summaries WHERE session_id=? AND start_seq=? AND end_seq=? AND source_hash=?", (session_id, start, end, source_hash)).fetchone()
            return row["content"] if row else None
        return await self._call(get)

    async def save_summary(self, session_id: str, start: int, end: int, source_hash: str, content: str) -> None:
        await self._call(lambda db: db.execute("INSERT OR IGNORE INTO summaries VALUES (?,?,?,?,?,?,?)", (str(uuid.uuid4()), session_id, start, end, source_hash, content, time.time())))

    async def delete_session(self, session_id: str) -> bool:
        return await self._call(lambda db: db.execute("DELETE FROM sessions WHERE id=?", (session_id,)).rowcount > 0)

    async def cleanup(self, retention_days: int) -> int:
        cutoff = time.time() - retention_days * 86400
        active_cutoff = time.time() - 3600
        return await self._call(lambda db: db.execute("DELETE FROM sessions WHERE last_active_at < ? AND id NOT IN (SELECT session_id FROM chat_requests WHERE status='running' AND created_at > ?)", (cutoff, active_cutoff)).rowcount)
