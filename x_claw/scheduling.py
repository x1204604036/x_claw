"""Persistent skill schedules. Dispatch is atomic; interrupted work is never replayed."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import time
import uuid
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS schedules (
 id TEXT PRIMARY KEY, definition TEXT NOT NULL, enabled INTEGER NOT NULL,
 next_run_at REAL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS scheduled_runs (
 id TEXT PRIMARY KEY, schedule_id TEXT NOT NULL, definition TEXT NOT NULL,
 scheduled_at REAL NOT NULL, status TEXT NOT NULL, created_at REAL NOT NULL,
 started_at REAL, finished_at REAL, session_id TEXT, result TEXT, error TEXT,
 UNIQUE(schedule_id, scheduled_at)
);
CREATE INDEX IF NOT EXISTS idx_scheduled_runs_status ON scheduled_runs(status,created_at);
CREATE INDEX IF NOT EXISTS idx_scheduled_runs_plan ON scheduled_runs(schedule_id,created_at);
"""


def next_time(definition, after):
    """Return the first occurrence strictly after UTC epoch `after`."""
    kind = definition['kind']
    if kind == 'once':
        return definition['run_at'] if definition['run_at'] > after else None
    if kind == 'interval':
        return after + definition['interval_seconds']
    zone = ZoneInfo(definition['timezone'])
    day = datetime.fromtimestamp(after, zone).date()
    hour, minute = map(int, definition['daily_time'].split(':'))
    for offset in range(370):
        naive = datetime.combine(day + timedelta(days=offset), datetime.min.time()).replace(hour=hour, minute=minute)
        local = naive.replace(tzinfo=zone, fold=0)
        stamp = local.timestamp()
        # Round trip rejects nonexistent local times. fold=0 chooses one occurrence.
        if datetime.fromtimestamp(stamp, zone).replace(tzinfo=None) == naive and stamp > after:
            return stamp
    raise ValueError('No valid daily occurrence')


class ScheduleStore:
    def __init__(self, store):
        self.store = store

    async def initialize(self):
        await self.store._call(lambda db: db.executescript(SCHEMA))

    async def recover(self):
        await self.store._call(lambda db: db.execute(
            "UPDATE scheduled_runs SET status='interrupted',finished_at=?,error=? WHERE status='running'",
            (time.time(), 'Service stopped during execution; inspect the session before running again')))

    @staticmethod
    def decode(row):
        if row is None:
            return None
        item = dict(row)
        item['definition'] = json.loads(item['definition'])
        if 'enabled' in item:
            item['enabled'] = bool(item['enabled'])
        if item.get('result'):
            item['result'] = json.loads(item['result'])
        return item

    async def plans(self):
        return await self.store._call(lambda db: [self.decode(row) for row in db.execute(
            'SELECT * FROM schedules ORDER BY created_at DESC')])

    async def save(self, definition, plan_id=None):
        now = time.time()
        definition = dict(definition)
        enabled = definition.pop('enabled', True)
        upcoming = next_time(definition, now)
        if enabled and upcoming is None:
            raise ValueError('Single execution time must be in the future')
        def write(db):
            db.execute('BEGIN IMMEDIATE')
            if plan_id:
                if not db.execute('SELECT 1 FROM schedules WHERE id=?', (plan_id,)).fetchone():
                    raise KeyError(plan_id)
                db.execute('UPDATE schedules SET definition=?,enabled=?,next_run_at=? WHERE id=?',
                           (json.dumps(definition), enabled, upcoming, plan_id))
                db.execute("UPDATE scheduled_runs SET status='cancelled',finished_at=? WHERE schedule_id=? AND status='pending'", (now, plan_id))
                target = plan_id
            else:
                target = str(uuid.uuid4())
                db.execute('INSERT INTO schedules VALUES (?,?,?,?,?)',
                           (target, json.dumps(definition), enabled, upcoming, now))
            return self.decode(db.execute('SELECT * FROM schedules WHERE id=?', (target,)).fetchone())
        return await self.store._call(write)

    async def toggle(self, plan_id, enabled):
        now = time.time()
        def change(db):
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM schedules WHERE id=?', (plan_id,)).fetchone()
            if row is None:
                raise KeyError(plan_id)
            upcoming = next_time(json.loads(row['definition']), now) if enabled else row['next_run_at']
            if enabled and upcoming is None:
                raise ValueError('Single execution time has passed; edit the plan')
            db.execute('UPDATE schedules SET enabled=?,next_run_at=? WHERE id=?', (enabled, upcoming, plan_id))
            if not enabled:
                db.execute("UPDATE scheduled_runs SET status='cancelled',finished_at=? WHERE schedule_id=? AND status='pending'", (now, plan_id))
            return self.decode(db.execute('SELECT * FROM schedules WHERE id=?', (plan_id,)).fetchone())
        return await self.store._call(change)

    async def delete(self, plan_id):
        def remove(db):
            db.execute('BEGIN IMMEDIATE')
            found = db.execute('DELETE FROM schedules WHERE id=?', (plan_id,)).rowcount
            db.execute("UPDATE scheduled_runs SET status='cancelled',finished_at=? WHERE schedule_id=? AND status='pending'", (time.time(), plan_id))
            return bool(found)
        return await self.store._call(remove)

    @staticmethod
    def enqueue(db, row, due, now):
        if db.execute("SELECT 1 FROM scheduled_runs WHERE schedule_id=? AND status IN ('pending','running')", (row['id'],)).fetchone():
            return None
        if db.execute("SELECT 1 FROM scheduled_runs s JOIN chat_requests c ON c.session_id=s.session_id AND c.client_message_id=s.id "
                      "WHERE s.schedule_id=? AND c.status IN ('running','waiting_approval','needs_reconciliation')", (row['id'],)).fetchone():
            return None
        run_id = str(uuid.uuid4())
        db.execute("INSERT INTO scheduled_runs (id,schedule_id,definition,scheduled_at,status,created_at) VALUES (?,?,?,?,'pending',?)",
                   (run_id, row['id'], row['definition'], due, now))
        return run_id

    async def dispatch(self, now=None):
        now = time.time() if now is None else now
        def dispatch(db):
            db.execute('BEGIN IMMEDIATE')
            count = 0
            for row in db.execute('SELECT * FROM schedules WHERE enabled=1 AND next_run_at<=?', (now,)).fetchall():
                # Keep a single overdue occurrence while this plan is already busy.
                if self.enqueue(db, row, row['next_run_at'], now):
                    upcoming = next_time(json.loads(row['definition']), now)
                    db.execute('UPDATE schedules SET next_run_at=?,enabled=? WHERE id=?',
                               (upcoming, upcoming is not None, row['id']))
                    count += 1
            return count
        return await self.store._call(dispatch)

    async def trigger(self, plan_id):
        def trigger(db):
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM schedules WHERE id=?', (plan_id,)).fetchone()
            if row is None:
                raise KeyError(plan_id)
            now = time.time()
            result = self.enqueue(db, row, now, now)
            if result is None:
                raise ValueError('This plan already has a pending or running execution')
            return result
        return await self.store._call(trigger)

    async def history(self, plan_id=None, limit=50, offset=0):
        def read(db):
            # Manual approval/resume/cancel uses the existing run controls. Reflect its result.
            for row in db.execute("SELECT s.id,c.status,c.response_json FROM scheduled_runs s JOIN chat_requests c "
                                  "ON c.session_id=s.session_id AND c.client_message_id=s.id "
                                  "WHERE s.status IN ('needs_attention','interrupted','failed') "
                                  "AND c.status IN ('succeeded','acceptance_failed','cancelled')").fetchall():
                status = {'succeeded':'succeeded','acceptance_failed':'failed','cancelled':'cancelled'}[row['status']]
                db.execute('UPDATE scheduled_runs SET status=?,result=?,error=NULL,finished_at=? WHERE id=?',
                           (status, row['response_json'], time.time(), row['id']))
            where, args = (' WHERE schedule_id=?', [plan_id]) if plan_id else ('', [])
            total = db.execute('SELECT COUNT(*) FROM scheduled_runs' + where, args).fetchone()[0]
            rows = db.execute('SELECT * FROM scheduled_runs' + where + ' ORDER BY created_at DESC,rowid DESC LIMIT ? OFFSET ?', [*args, limit, offset])
            return {'total': total, 'runs': [self.decode(row) for row in rows]}
        return await self.store._call(read)

    async def claim(self):
        def claim(db):
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT * FROM scheduled_runs WHERE status='pending' ORDER BY created_at,rowid LIMIT 1").fetchone()
            if row is None:
                return None
            now, session_id = time.time(), str(uuid.uuid4())
            db.execute('INSERT INTO sessions (id,created_at,last_active_at) VALUES (?,?,?)', (session_id, now, now))
            db.execute("UPDATE scheduled_runs SET status='running',session_id=?,started_at=? WHERE id=?", (session_id, now, row['id']))
            return self.decode(db.execute('SELECT * FROM scheduled_runs WHERE id=?', (row['id'],)).fetchone())
        return await self.store._call(claim)

    async def finish(self, run_id, status, result=None, error=None):
        await self.store._call(lambda db: db.execute(
            "UPDATE scheduled_runs SET status=?,result=?,error=?,finished_at=? WHERE id=? AND status='running'",
            (status, json.dumps(result, ensure_ascii=False) if result is not None else None, error, time.time(), run_id)))


class ScheduleWorker:
    def __init__(self, jobs, sessions, skills, settings, admission):
        self.jobs, self.sessions, self.skills = jobs, sessions, skills
        self.settings, self.admission = settings, admission
        self.wake = asyncio.Event()

    async def dispatch_loop(self):
        while True:
            try:
                await self.jobs.dispatch()
            except Exception:
                logger.exception('Schedule dispatch failed')
            await asyncio.sleep(1)

    async def process_once(self):
        if not self.admission.enter():
            return False
        job = None
        try:
            job = await self.jobs.claim()
            if job is None:
                return False
            definition = job['definition']
            if not self.settings.skills_enabled:
                raise ValueError('Skills are disabled')
            skill = await self.skills.load(definition['skill'])
            prompt = ('执行已由用户配置的定时技能任务。遵守现有工具权限；不要创建新的定时计划。\n'
                      f"技能：{definition['skill']}\n技能指令：\n{skill['instructions']}\n"
                      f"本次输入参数：\n{json.dumps(definition['inputs'], ensure_ascii=False)}")
            result = await self.sessions.chat(job['session_id'], job['id'], definition['model'], prompt)
            status = 'failed' if result.get('acceptance', {}).get('passed') is False else 'succeeded'
            await self.jobs.finish(job['id'], status, result=result)
        except asyncio.CancelledError:
            if job:
                await self.jobs.finish(job['id'], 'interrupted', error='Service stopped during execution; inspect the session before running again')
            raise
        except Exception as exc:
            if job:
                from x_claw.agent.runtime import RunSuspended
                status = ('cancelled' if exc.status == 'cancelled' else 'needs_attention') if isinstance(exc, RunSuspended) else 'failed'
                # Keep diagnostics bounded; details remain in the existing run trace.
                await self.jobs.finish(job['id'], status, error=type(exc).__name__)
            else:
                raise
        finally:
            self.admission.leave()
        return True

    async def run(self):
        while True:
            self.wake.clear()
            try:
                if await self.process_once():
                    continue
            except Exception:
                logger.exception('Scheduled execution failed')
            try:
                await asyncio.wait_for(self.wake.wait(), 1)
            except TimeoutError:
                pass
