"""Durable extraction outbox, shared with the turn completion transaction."""
import json
import time
import uuid


JOB_SCHEMA = """CREATE TABLE IF NOT EXISTS memory_jobs (
    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL, owner_id TEXT NOT NULL DEFAULT 'local', model TEXT NOT NULL,
    user_text TEXT NOT NULL, source_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0, available_at REAL NOT NULL, lease_until REAL,
    claim_token TEXT, result_json TEXT, error TEXT, created_at REAL NOT NULL, finished_at REAL
)"""


def migrate_jobs(db):
    columns = {row[1] for row in db.execute('PRAGMA table_info(memory_jobs)')}
    if 'extraction_json' not in columns:
        db.execute('ALTER TABLE memory_jobs ADD COLUMN extraction_json TEXT')


class MemoryJobStore:
    def __init__(self, memories):
        self.memories = memories

    @staticmethod
    def _decode(row):
        if row is None:
            return None
        item = dict(row)
        item["result"] = json.loads(item.pop("result_json") or "null")
        return item

    async def claim(self, lease_seconds: float, job_id: str | None = None):
        now, token = time.time(), str(uuid.uuid4())
        def claim(db):
            db.execute("BEGIN IMMEDIATE")
            # A worker may die on its final attempt; do not leave that lease stuck forever.
            db.execute("UPDATE memory_jobs SET status='failed',error='worker lease expired',finished_at=? "
                       "WHERE status='running' AND lease_until<? AND attempts>=3 AND extraction_json IS NULL", (now, now))
            sql = "SELECT * FROM memory_jobs WHERE (attempts<3 OR extraction_json IS NOT NULL) AND ((status='pending' AND available_at<=?) OR (status='running' AND lease_until<?))"
            args = [now, now]
            if job_id:
                sql += " AND id=?"
                args.append(job_id)
            row = db.execute(sql + " ORDER BY source_at,id LIMIT 1", args).fetchone()
            if row is None:
                return None
            db.execute("UPDATE memory_jobs SET status='running',attempts=attempts+1,lease_until=?,claim_token=? WHERE id=?",
                       (now + lease_seconds, token, row["id"]))
            return dict(db.execute("SELECT * FROM memory_jobs WHERE id=?", (row["id"],)).fetchone())
        return await self.memories._call(claim)

    async def fail(self, job, error: str):
        now = time.time()
        def fail(db):
            row = db.execute('SELECT extraction_json FROM memory_jobs WHERE id=?', (job['id'],)).fetchone()
            terminal = job['attempts'] >= 3 and row is not None and row['extraction_json'] is None
            db.execute("UPDATE memory_jobs SET status=?,error=?,available_at=?,lease_until=NULL,finished_at=? WHERE id=? AND claim_token=? AND status='running'",
                       ('failed' if terminal else 'pending', error[:500], now + min(30, 2 ** min(job['attempts'], 5)),
                        now if terminal else None, job['id'], job['claim_token']))
        await self.memories._call(fail)

    async def save_extraction(self, job, extraction):
        now = time.time()
        return await self.memories._call(lambda db: db.execute(
            "UPDATE memory_jobs SET extraction_json=? WHERE id=? AND claim_token=? AND status='running' AND lease_until>?",
            (json.dumps(extraction, ensure_ascii=False), job['id'], job['claim_token'], now)).rowcount > 0)

    async def get(self, job_id):
        def fetch(db):
            row = db.execute("SELECT id,session_id,turn_id,status,attempts,result_json,error,created_at,finished_at FROM memory_jobs WHERE id=?", (job_id,)).fetchone()
            return self._decode(row)
        return await self.memories._call(fetch)

    async def recent(self, limit=20):
        return await self.memories._call(lambda db: [self._decode(row) for row in db.execute(
            "SELECT id,session_id,turn_id,status,attempts,result_json,error,created_at,finished_at FROM memory_jobs ORDER BY created_at DESC LIMIT ?", (limit,))])
