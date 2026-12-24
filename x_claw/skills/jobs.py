"""Leased SQLite outbox for skill learning; expired claimants cannot commit."""
import json
import time
import uuid


class SkillJobStore:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def _decode(row):
        if row is None:
            return None
        item = dict(row)
        item["result"] = json.loads(item.pop("result_json") or "null")
        return item

    async def claim(self, lease_seconds, job_id=None):
        now, token = time.time(), str(uuid.uuid4())
        def claim(db):
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE skill_learning_jobs SET status='failed',error='worker lease expired',finished_at=? WHERE status='running' AND lease_until<? AND attempts>=3", (now, now))
            sql = "SELECT * FROM skill_learning_jobs WHERE attempts<3 AND ((status='pending' AND available_at<=?) OR (status='running' AND lease_until<?))"
            args = [now, now]
            if job_id:
                sql += " AND id=?"
                args.append(job_id)
            row = db.execute(sql + " ORDER BY created_at,id LIMIT 1", args).fetchone()
            if row is None:
                return None
            db.execute("UPDATE skill_learning_jobs SET status='running',attempts=attempts+1,lease_until=?,claim_token=? WHERE id=?", (now + lease_seconds, token, row["id"]))
            return dict(db.execute("SELECT * FROM skill_learning_jobs WHERE id=?", (row["id"],)).fetchone())
        return await self.store._call(claim)

    async def finish(self, job, result):
        now = time.time()
        return await self.store._call(lambda db: bool(db.execute(
            "UPDATE skill_learning_jobs SET status='succeeded',result_json=?,error=NULL,lease_until=NULL,finished_at=? WHERE id=? AND claim_token=? AND status='running' AND lease_until>?",
            (json.dumps(result, ensure_ascii=False), now, job["id"], job["claim_token"], now)).rowcount))

    async def fail(self, job, error):
        now = time.time()
        terminal = job["attempts"] >= 3
        await self.store._call(lambda db: db.execute(
            "UPDATE skill_learning_jobs SET status=?,error=?,available_at=?,lease_until=NULL,finished_at=? WHERE id=? AND claim_token=? AND status='running' AND lease_until>?",
            ("failed" if terminal else "pending", error[:300], now + min(30, 2 ** job["attempts"]), now if terminal else None,
             job["id"], job["claim_token"], now)))

    async def get(self, job_id):
        return await self.store._call(lambda db: self._decode(db.execute("SELECT * FROM skill_learning_jobs WHERE id=?", (job_id,)).fetchone()))

    async def recent(self, limit=20):
        return await self.store._call(lambda db: [self._decode(row) for row in db.execute(
            "SELECT * FROM skill_learning_jobs ORDER BY created_at DESC,id LIMIT ?", (limit,))])

    async def cleanup(self, retention_days):
        cutoff = time.time() - retention_days * 86400
        return await self.store._call(lambda db: db.execute(
            "DELETE FROM skill_learning_experiences WHERE created_at<? AND id NOT IN (SELECT id FROM skill_learning_jobs WHERE status IN ('pending','running'))", (cutoff,)).rowcount)
