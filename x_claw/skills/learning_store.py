"""Intermediate evidence/outbox only; executable skill artifacts live in files."""
import json
import time

from x_claw.skills.filesystem import render_skill, publish_skill


SCHEMA = """
CREATE TABLE IF NOT EXISTS skill_learning_experiences (
    id TEXT PRIMARY KEY REFERENCES chat_requests(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    model TEXT NOT NULL, user_text TEXT NOT NULL, calls_json TEXT NOT NULL,
    recalled_json TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_learning_jobs (
    id TEXT PRIMARY KEY REFERENCES skill_learning_experiences(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    available_at REAL NOT NULL, lease_until REAL, claim_token TEXT, result_json TEXT,
    error TEXT, created_at REAL NOT NULL, finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_skill_learning_jobs ON skill_learning_jobs(status,available_at);
CREATE TABLE IF NOT EXISTS skill_learning_publications (
    name TEXT PRIMARY KEY, path TEXT NOT NULL, created_at REAL NOT NULL
);
"""


class LearningStore:
    def __init__(self, sessions, files):
        self._call = sessions._call
        self.files = files

    async def initialize(self):
        await self._call(lambda db: db.executescript(SCHEMA))

    @staticmethod
    def _experience(row):
        item = dict(row)
        item['calls'] = json.loads(item.pop('calls_json'))
        item['recalled_skills'] = json.loads(item.pop('recalled_json'))
        return item

    async def experience(self, identity):
        def fetch(db):
            row = db.execute('SELECT * FROM skill_learning_experiences WHERE id=?', (identity,)).fetchone()
            return self._experience(row) if row else None
        return await self._call(fetch)

    async def experiences(self, limit=100, *, before=None, predicate=None):
        def fetch(db):
            rows = db.execute('SELECT * FROM skill_learning_experiences WHERE created_at<? ORDER BY created_at DESC,id',
                              (before if before is not None else time.time() + 1,))
            result = []
            for row in rows:
                item = self._experience(row)
                if predicate is None or predicate(item):
                    result.append(item)
                    if len(result) >= limit:
                        break
            return result
        return await self._call(fetch)

    async def publish(self, definition, *, source_ids, job):
        raw = render_skill(definition)
        def commit(db):
            db.execute('BEGIN IMMEDIATE')
            if not db.execute("SELECT 1 FROM skill_learning_jobs WHERE id=? AND claim_token=? AND status='running' AND lease_until>?",
                              (job['id'], job['claim_token'], time.time())).fetchone():
                return None
            for identity in source_ids:
                if not db.execute('SELECT 1 FROM skill_learning_experiences WHERE id=?', (identity,)).fetchone():
                    return None
            name = definition['name']
            if db.execute('SELECT 1 FROM skill_learning_publications WHERE name=?', (name,)).fetchone():
                return {'outcome': 'protected', 'skill_id': name}
            # Publication is create-only. Existing/manual directories win, including
            # files changed while a model review was in flight.
            path = publish_skill(self.files.root, name, raw)
            if path is None:
                db.execute('INSERT INTO skill_learning_publications VALUES (?,?,?)',
                           (name, f'skills/{name}/SKILL.md', time.time()))
                return {'outcome': 'protected', 'skill_id': name}
            db.execute('INSERT INTO skill_learning_publications VALUES (?,?,?)', (name, path, time.time()))
            return {'outcome': 'activated', 'skill_id': name, 'path': path}
        return await self._call(commit)
