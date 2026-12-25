"""Durable, leased profile extraction jobs committed with successful turns."""
import json
import time
import uuid


class PersonaJobs:
    def __init__(self, store):
        self._call = store._call

    @staticmethod
    def decode(row):
        if row is None:
            return None
        item = dict(row)
        for key in ('plan', 'result'):
            item[key] = json.loads(item.pop(key + '_json') or 'null')
        return item

    async def claim(self, lease_seconds, job_id=None):
        def claim(db):
            now, token = time.time(), str(uuid.uuid4())
            db.execute('BEGIN IMMEDIATE')
            # A journaled plan is recoverable even if the model used its final attempt.
            db.execute("UPDATE persona_jobs SET status='failed',error='worker lease expired',finished_at=? WHERE status='running' AND lease_until<? AND attempts>=3 AND plan_json IS NULL", (now, now))
            sql = "SELECT * FROM persona_jobs WHERE (attempts<3 OR plan_json IS NOT NULL) AND ((status='pending' AND available_at<=?) OR (status='running' AND lease_until<?))"
            args = [now, now]
            if job_id:
                sql += ' AND id=?'
                args.append(job_id)
            else:
                # Unified jobs are driven by the memory worker, never a second LLM call.
                sql += ' AND unified=0'
            row = db.execute(sql + ' ORDER BY source_at,id LIMIT 1', args).fetchone()
            if row is None:
                return None
            db.execute("UPDATE persona_jobs SET status='running',attempts=attempts+1,lease_until=?,claim_token=? WHERE id=?", (now + lease_seconds, token, row['id']))
            return self.decode(db.execute('SELECT * FROM persona_jobs WHERE id=?', (row['id'],)).fetchone())
        return await self._call(claim)

    async def fail(self, job, error):
        def fail(db):
            now = time.time()
            row = db.execute("SELECT plan_json FROM persona_jobs WHERE id=? AND claim_token=? AND status='running' AND lease_until>?", (job['id'], job['claim_token'], now)).fetchone()
            if row is None:
                return
            terminal = job['attempts'] >= 3 and row['plan_json'] is None
            db.execute("UPDATE persona_jobs SET status=?,error=?,available_at=?,lease_until=NULL,finished_at=? WHERE id=? AND claim_token=?",
                       ('failed' if terminal else 'pending', error[:200], now + min(30, 2 ** min(job['attempts'], 5)), now if terminal else None, job['id'], job['claim_token']))
        await self._call(fail)

    async def get(self, job_id):
        return await self._call(lambda db: self.decode(db.execute('SELECT * FROM persona_jobs WHERE id=?', (job_id,)).fetchone()))

    async def reject(self, job, error):
        """A deterministic validation/budget error cannot be repaired by replaying the same plan."""
        await self._call(lambda db: db.execute(
            "UPDATE persona_jobs SET status='failed',error=?,lease_until=NULL,finished_at=? WHERE id=? AND claim_token=? AND status='running' AND lease_until>?",
            (str(error)[:200], time.time(), job['id'], job['claim_token'], time.time())))

    async def recent(self):
        return await self._call(lambda db: [self.decode(row) for row in db.execute('SELECT * FROM persona_jobs ORDER BY created_at DESC,id LIMIT 20')])
