"""SQLite storage for completed turns, request idempotency and traces."""
import asyncio
import json
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from x_claw.observability.tracing import safe_data, safe_text
from x_claw.memory.jobs import JOB_SCHEMA
from x_claw.skills.evidence import execution_previews
from x_claw.skills.learning_store import SCHEMA as LEARNING_SCHEMA
from x_claw.persona.schema import SCHEMA as PERSONA_SCHEMA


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
        task = asyncio.create_task(asyncio.to_thread(self._run, operation))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # SQLite cannot be cancelled mid-thread; close the connection before teardown.
            await task
            raise

    async def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        def init(db):
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_versions'").fetchone():
                version = db.execute('SELECT MAX(version) FROM schema_versions').fetchone()[0]
                if version is not None and version > 2:
                    raise ValueError('Database schema is newer than this application; use a compatible version or backup')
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
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY REFERENCES chat_requests(id) ON DELETE CASCADE,
                    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    model TEXT NOT NULL, input_preview TEXT NOT NULL,
                    http_request_id TEXT, created_at REAL NOT NULL, finished_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_runs_session ON runs(session_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS run_steps (
                    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                    parent_step_id TEXT, kind TEXT NOT NULL, name TEXT NOT NULL,
                    status TEXT NOT NULL, input_json TEXT, output_json TEXT, error TEXT,
                    started_at REAL NOT NULL, finished_at REAL, duration_ms REAL
                );
                CREATE INDEX IF NOT EXISTS idx_steps_run ON run_steps(run_id, started_at);
            """)
            db.execute(JOB_SCHEMA)
            from x_claw.agent.runtime import SCHEMA as RUNTIME_SCHEMA
            db.executescript(RUNTIME_SCHEMA)
            from x_claw.models.accounting import SCHEMA as ACCOUNTING_SCHEMA
            db.executescript(ACCOUNTING_SCHEMA)
            columns = {row[1] for row in db.execute('PRAGMA table_info(model_usage)')}
            if 'cost_units' not in columns:
                from decimal import Decimal, ROUND_CEILING
                db.execute('ALTER TABLE model_usage ADD COLUMN cost_units INTEGER')
                for row in db.execute('SELECT id,cost FROM model_usage WHERE cost IS NOT NULL').fetchall():
                    units = int((Decimal(str(row['cost']))*1_000_000_000).to_integral_value(rounding=ROUND_CEILING))
                    db.execute('UPDATE model_usage SET cost_units=? WHERE id=?', (units, row['id']))
            db.execute('INSERT OR IGNORE INTO schema_versions VALUES (1,?)', (time.time(),))
            db.execute('INSERT OR IGNORE INTO schema_versions VALUES (2,?)', (time.time(),))
            db.executescript(LEARNING_SCHEMA)
            db.executescript(PERSONA_SCHEMA)
            from x_claw.memory.jobs import migrate_jobs
            migrate_jobs(db)
            if 'unified' not in {row[1] for row in db.execute('PRAGMA table_info(persona_jobs)')}:
                db.execute('ALTER TABLE persona_jobs ADD COLUMN unified INTEGER NOT NULL DEFAULT 0')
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

    async def list_sessions(self, query='', *, limit=50, offset=0):
        def get(db):
            condition = 'instr(lower(s.id), ?) > 0'
            search = query.strip().lower()
            total = db.execute(f'SELECT COUNT(*) FROM sessions s WHERE {condition}', (search,)).fetchone()[0]
            rows = db.execute(f'''SELECT s.id AS session_id,s.created_at,s.last_active_at,
                (SELECT COUNT(*) FROM turns t WHERE t.session_id=s.id) AS turn_count,
                COALESCE((SELECT substr(t.user_text,1,80) FROM turns t WHERE t.session_id=s.id ORDER BY t.seq LIMIT 1),'') AS preview
                FROM sessions s WHERE {condition} ORDER BY s.last_active_at DESC,s.id DESC LIMIT ? OFFSET ?''',
                (search, limit, offset)).fetchall()
            return {'sessions': [dict(row) for row in rows], 'total': total, 'limit': limit, 'offset': offset}
        return await self._call(get)

    async def session_history(self, session_id, *, limit=100, offset=0):
        def get(db):
            row = db.execute('SELECT id AS session_id,created_at,last_active_at FROM sessions WHERE id=?', (session_id,)).fetchone()
            if row is None:
                return None
            total = db.execute('SELECT COUNT(*) FROM turns WHERE session_id=?', (session_id,)).fetchone()[0]
            turns = db.execute('SELECT * FROM turns WHERE session_id=? ORDER BY seq LIMIT ? OFFSET ?',
                               (session_id, limit, offset)).fetchall()
            return {**dict(row), 'turns': [dict(turn) for turn in turns], 'total': total, 'limit': limit, 'offset': offset}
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
            active = db.execute("SELECT q.id FROM chat_requests q JOIN runs r ON r.id=q.id WHERE q.session_id=? AND q.status IN ('running','interrupted','waiting_approval','needs_reconciliation') LIMIT 1", (session_id,)).fetchone()
            if active:
                from x_claw.memory.service import SessionConflict
                raise SessionConflict('Resolve or cancel the unfinished run before starting another message')
            request_id = str(uuid.uuid4())
            db.execute("INSERT INTO chat_requests (id,session_id,client_message_id,status,created_at) VALUES (?,?,?,?,?)", (request_id, session_id, client_message_id, "running", time.time()))
            return {"id": request_id, "status": "new"}
        return await self._call(begin)

    async def mark_side_effect(self, request_id: str) -> None:
        await self._call(lambda db: db.execute("UPDATE chat_requests SET side_effect_started=1 WHERE id=?", (request_id,)))

    async def complete(self, session_id: str, request_id: str, client_message_id: str, user_text: str, model: str, result: dict[str, Any], *, memory_job: bool = False, skill_job: bool = False, persona_job: bool = False) -> dict[str, Any]:
        now = time.time()
        turn_id = str(uuid.uuid4())
        def commit(db):
            db.execute('BEGIN IMMEDIATE')
            # Scheduled task instructions are not user facts, including on manual resume.
            scheduled = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='scheduled_runs'").fetchone()
            learn = not (scheduled and db.execute(
                'SELECT 1 FROM scheduled_runs WHERE id=? AND session_id=?',
                (client_message_id, session_id)).fetchone())
            request = db.execute('SELECT status FROM chat_requests WHERE id=?', (request_id,)).fetchone()
            if request and request['status'] == 'cancelled':
                from x_claw.agent.runtime import RunSuspended
                raise RunSuspended('cancelled')
            row = db.execute("SELECT next_seq FROM sessions WHERE id=?", (session_id,)).fetchone()
            if row is None:
                raise KeyError("session not found")
            db.execute("INSERT INTO turns VALUES (?,?,?,?,?,?,?,?)", (turn_id, session_id, row["next_seq"], client_message_id, user_text, result["content"], model, now))
            db.execute("UPDATE sessions SET next_seq=next_seq+1,last_active_at=? WHERE id=?", (now, session_id))
            response = {"session_id": session_id, "turn_id": turn_id, "run_id": request_id, "model": model, **result}
            accepted = result.get('acceptance', {}).get('passed', True)
            if learn and persona_job and accepted:
                source_at = db.execute('SELECT created_at FROM chat_requests WHERE id=?', (request_id,)).fetchone()[0]
                db.execute('INSERT INTO persona_jobs(id,session_id,model,user_text,source_at,available_at,created_at,unified) VALUES (?,?,?,?,?,?,?,?)',
                           (request_id, session_id, model, user_text, source_at, now, now, int(memory_job)))
                response['persona_job_id'] = request_id
            if learn and memory_job and accepted:
                source_at = db.execute("SELECT created_at FROM chat_requests WHERE id=?", (request_id,)).fetchone()[0]
                db.execute("INSERT INTO memory_jobs (id,session_id,turn_id,model,user_text,source_at,available_at,created_at) VALUES (?,?,?,?,?,?,?,?)",
                           (request_id, session_id, turn_id, model, user_text, source_at, now, now))
                response["memory_job_id"] = request_id
            if learn and skill_job and accepted and result.get('tool_calls'):
                db.execute('INSERT INTO skill_learning_experiences VALUES (?,?,?,?,?,?,?)',
                           (request_id, session_id, model, safe_text(user_text, 2000),
                            json.dumps(execution_previews(result['tool_calls']), ensure_ascii=False),
                            json.dumps(result.get('recalled_skills', [])), now))
                db.execute('INSERT INTO skill_learning_jobs (id,available_at,created_at) VALUES (?,?,?)',
                           (request_id, now, now))
                response['skill_job_id'] = request_id
            db.execute("UPDATE chat_requests SET status=?,response_json=? WHERE id=?", ('succeeded' if accepted else 'acceptance_failed', json.dumps(response, ensure_ascii=False), request_id))
            db.execute("UPDATE runs SET finished_at=? WHERE id=?", (now, request_id))
            return response
        return await self._call(commit)

    async def fail(self, request_id: str, error: str) -> None:
        def fail(db):
            db.execute("UPDATE chat_requests SET status='failed',error=? WHERE id=? AND status NOT IN ('cancelled','succeeded')", (safe_text(error), request_id))
            db.execute("UPDATE runs SET finished_at=? WHERE id=?", (time.time(), request_id))
        await self._call(fail)

    async def trace(self, session_id: str, request_id: str, step: int, event: str, payload: Any) -> None:
        await self._call(lambda db: db.execute("INSERT INTO trace_events (session_id,chat_request_id,step,event_type,payload,created_at) VALUES (?,?,?,?,?,?)", (session_id, request_id, step, event, json.dumps(safe_data(payload), ensure_ascii=False), time.time())))

    async def start_run(self, session_id: str, request_id: str, model: str, content: str, http_id: str | None) -> None:
        await self._call(lambda db: db.execute(
            "INSERT INTO runs (id,session_id,model,input_preview,http_request_id,created_at) VALUES (?,?,?,?,?,?)",
            (request_id, session_id, model, safe_text(content), http_id, time.time()),
        ))

    async def start_step(self, session_id: str, run_id: str, kind: str, name: str, details: Any, parent_step_id: str | None = None) -> str:
        step_id = str(uuid.uuid4())
        await self._call(lambda db: db.execute(
            "INSERT INTO run_steps (id,run_id,session_id,parent_step_id,kind,name,status,input_json,started_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (step_id, run_id, session_id, parent_step_id, kind, name, "running", json.dumps(safe_data(details), ensure_ascii=False), time.time()),
        ))
        return step_id

    async def finish_step(self, step_id: str, status: str, details: Any = None, error: str | None = None) -> None:
        now = time.time()
        await self._call(lambda db: db.execute(
            "UPDATE run_steps SET status=?,output_json=?,error=?,finished_at=?,duration_ms=ROUND((? - started_at)*1000,1) WHERE id=?",
            (status, json.dumps(safe_data(details), ensure_ascii=False), safe_text(error) if error else None, now, now, step_id),
        ))

    async def list_runs(self, session_id: str, limit: int = 50) -> list[dict[str, Any]]:
        def get(db):
            rows = db.execute("""SELECT r.*,q.status,q.error,q.client_message_id
                FROM runs r JOIN chat_requests q ON q.id=r.id
                WHERE r.session_id=? ORDER BY r.created_at DESC LIMIT ?""", (session_id, limit)).fetchall()
            return [dict(row) | {"error": safe_text(row["error"]) if row["error"] else None} for row in rows]
        return await self._call(get)

    async def get_run(self, session_id: str, run_id: str) -> dict[str, Any] | None:
        def get(db):
            row = db.execute("""SELECT r.*,q.status,q.error,q.client_message_id
                FROM runs r JOIN chat_requests q ON q.id=r.id
                WHERE r.session_id=? AND r.id=?""", (session_id, run_id)).fetchone()
            if row is None:
                return None
            run = dict(row)
            if run["error"]:
                run["error"] = safe_text(run["error"])
            steps = db.execute("SELECT * FROM run_steps WHERE run_id=? ORDER BY started_at,id", (run_id,)).fetchall()
            run["steps"] = [dict(step) | {
                "input": json.loads(step["input_json"]) if step["input_json"] else None,
                "output": json.loads(step["output_json"]) if step["output_json"] else None,
            } for step in steps]
            for step in run["steps"]:
                step.pop("input_json", None)
                step.pop("output_json", None)
            events = db.execute("SELECT id,step,event_type,payload,created_at FROM trace_events WHERE session_id=? AND chat_request_id=? ORDER BY id", (session_id, run_id)).fetchall()
            run["events"] = [dict(event) | {"payload": safe_data(json.loads(event["payload"]))} for event in events]
            return run
        return await self._call(get)

    async def get_summary(self, session_id: str, start: int, end: int, source_hash: str) -> str | None:
        def get(db):
            row = db.execute("SELECT content FROM summaries WHERE session_id=? AND start_seq=? AND end_seq=? AND source_hash=?", (session_id, start, end, source_hash)).fetchone()
            return row["content"] if row else None
        return await self._call(get)

    async def save_summary(self, session_id: str, start: int, end: int, source_hash: str, content: str) -> None:
        await self._call(lambda db: db.execute("INSERT OR IGNORE INTO summaries VALUES (?,?,?,?,?,?,?)", (str(uuid.uuid4()), session_id, start, end, source_hash, content, time.time())))

    async def delete_session(self, session_id: str) -> bool:
        def delete(db):
            return db.execute("DELETE FROM sessions WHERE id=?", (session_id,)).rowcount > 0
        return await self._call(delete)

    async def cleanup(self, retention_days: int) -> int:
        cutoff = time.time() - retention_days * 86400
        active_cutoff = time.time() - 3600
        return await self._call(lambda db: db.execute("DELETE FROM sessions WHERE last_active_at < ? AND id NOT IN (SELECT session_id FROM chat_requests WHERE status='running' AND created_at > ?)", (cutoff, active_cutoff)).rowcount)
