"""Durable checkpoints and an intent/result ledger. One application process only."""
import asyncio
import json
import time
import os
import posixpath
from pathlib import Path
from fnmatch import fnmatchcase

from x_claw.observability.tracing import safe_data


SCHEMA = """
CREATE TABLE IF NOT EXISTS run_checkpoints (
 run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
 state_json TEXT NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tool_executions (
 run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
 execution_id TEXT NOT NULL, name TEXT NOT NULL, arguments_json TEXT NOT NULL,
 status TEXT NOT NULL, approved INTEGER NOT NULL DEFAULT 0,
 result TEXT, updated_at REAL NOT NULL, PRIMARY KEY(run_id, execution_id)
);
"""


class RunSuspended(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(status)


async def recover_runs(store):
    def recover(db):
        db.execute("UPDATE model_usage SET status='unknown' WHERE status='reserved'")
        db.execute("UPDATE tool_executions SET status='unknown' WHERE status='running'")
        db.execute("UPDATE chat_requests SET status='interrupted' WHERE status='running'")
        db.execute("UPDATE run_steps SET status='interrupted',finished_at=? WHERE status='running'", (time.time(),))
    await store._call(recover)


class RunRuntime:
    def __init__(self, store, run_id, tools, policy=(), resource_root=None):
        self.store, self.run_id, self.tools, self.policy = store, run_id, tools, policy
        self.resource_root = Path(resource_root).resolve() if resource_root is not None else None

    async def save(self, state):
        await self.store._call(lambda db: db.execute(
            'INSERT OR REPLACE INTO run_checkpoints VALUES (?,?,?)',
            (self.run_id, json.dumps(state, ensure_ascii=False), time.time())))

    async def load(self):
        def load(db):
            row = db.execute('SELECT state_json FROM run_checkpoints WHERE run_id=?', (self.run_id,)).fetchone()
            return json.loads(row[0]) if row else None
        return await self.store._call(load)

    async def suspend(self, status):
        def transition(db):
            db.execute("UPDATE chat_requests SET status=? WHERE id=? AND status NOT IN ('cancelled','succeeded')", (status, self.run_id))
            row = db.execute('SELECT status FROM chat_requests WHERE id=?', (self.run_id,)).fetchone()
            return row[0] if row else 'cancelled'
        raise RunSuspended(await self.store._call(transition))

    async def check_control(self):
        row = await self.store._call(lambda db: db.execute('SELECT status FROM chat_requests WHERE id=?', (self.run_id,)).fetchone())
        if row is None:
            raise RunSuspended('cancelled')
        if row[0] == 'cancelled':
            raise RunSuspended('cancelled')

    def decision(self, name, arguments):
        # Last matching rule wins. Filesystem protections remain in tool handlers.
        action = 'allow'
        resource = arguments.get('path') if isinstance(arguments, dict) else None
        if isinstance(resource, str):
            resource = resource.replace('\\', '/')
            if self.resource_root:
                try:
                    resource = (self.resource_root / resource).resolve().relative_to(self.resource_root).as_posix()
                except ValueError:
                    return 'deny'
            else:
                resource = posixpath.normpath(resource)
            if os.name == 'nt':
                resource = resource.casefold()
        for rule in self.policy:
            pattern = posixpath.normpath(rule.get('path', '*').replace('\\', '/'))
            if os.name == 'nt':
                pattern = pattern.casefold()
            if fnmatchcase(name, rule['tool']) and ('path' not in rule or
                    isinstance(resource, str) and fnmatchcase(resource, pattern)):
                action = rule['action']
        return action

    async def execute(self, execution_id, name, arguments):
        await self.check_control()
        try:
            args = json.loads(arguments) if isinstance(arguments, str) else arguments
        except (ValueError, TypeError):
            return await self.tools.execute(name, arguments)
        encoded = json.dumps(args, sort_keys=True, ensure_ascii=False)
        def intent(db):
            db.execute('INSERT OR IGNORE INTO tool_executions VALUES (?,?,?,?,?,0,NULL,?)',
                       (self.run_id, execution_id, name, encoded, 'pending', time.time()))
            return dict(db.execute('SELECT * FROM tool_executions WHERE run_id=? AND execution_id=?', (self.run_id, execution_id)).fetchone())
        row = await self.store._call(intent)
        if row['name'] != name or row['arguments_json'] != encoded:
            raise ValueError('execution ID reused with different arguments')
        if row['status'] in {'succeeded', 'failed', 'denied'}:
            return row['result']
        if row['status'] in {'running', 'unknown'}:
            await self.suspend('needs_reconciliation')
        decision = self.decision(name, args)
        if decision == 'deny':
            result = json.dumps({'error': 'tool denied by policy', 'code': 'permission_denied'})
            await self.finish(execution_id, 'denied', result)
            return result
        if decision == 'approve' and not row['approved']:
            await self.suspend('waiting_approval')
        await self.store._call(lambda db: db.execute(
            "UPDATE tool_executions SET status='running',updated_at=? WHERE run_id=? AND execution_id=?",
            (time.time(), self.run_id, execution_id)))
        try:
            if not self.tools.catalog.get(name, {}).get('read_only', False):
                await self.store.mark_side_effect(self.run_id)
            result = await self.tools.execute(name, arguments, detailed=True)
        except BaseException:
            await self.finish(execution_id, 'unknown', None)
            raise
        failed = isinstance(json.loads(result), dict) and 'error' in json.loads(result)
        read_only = self.tools.catalog.get(name, {}).get('read_only', False)
        if failed and not read_only and name in self.tools.catalog and json.loads(result).get('code') != 'invalid_arguments':
            await self.finish(execution_id, 'unknown', result)
            await self.suspend('needs_reconciliation')
        await self.finish(execution_id, 'failed' if failed else 'succeeded', result)
        await self.check_control()
        return result

    async def finish(self, execution_id, status, result):
        await self.store._call(lambda db: db.execute(
            'UPDATE tool_executions SET status=?,result=?,updated_at=? WHERE run_id=? AND execution_id=?',
            (status, result, time.time(), self.run_id, execution_id)))

    async def approve(self, execution_id):
        changed = await self.store._call(lambda db: db.execute(
            "UPDATE tool_executions SET approved=1 WHERE run_id=? AND execution_id=? AND status='pending'",
            (self.run_id, execution_id)).rowcount)
        if not changed:
            raise ValueError('only pending executions can be approved')

    async def resolve(self, execution_id, *, result=None, not_executed=False):
        if (result is None and not not_executed) or (result is not None and not_executed):
            raise ValueError('provide result OR not_executed=true')
        if result is not None:
            json.loads(result)
        changed = await self.store._call(lambda db: db.execute(
            "UPDATE tool_executions SET status=?,result=?,updated_at=? WHERE run_id=? AND execution_id=? AND status='unknown'",
            ('pending' if not_executed else 'succeeded', result, time.time(), self.run_id, execution_id)).rowcount)
        if not changed:
            raise ValueError('only unknown executions can be reconciled')

    async def ledger(self):
        rows = await self.store._call(lambda db: db.execute(
            'SELECT * FROM tool_executions WHERE run_id=? ORDER BY updated_at,execution_id', (self.run_id,)).fetchall())
        return [{'execution_id': r['execution_id'], 'name': r['name'], 'status': r['status'],
                 'approved': bool(r['approved']), 'arguments': safe_data(json.loads(r['arguments_json'])),
                 'result': safe_data(r['result'])} for r in rows]
