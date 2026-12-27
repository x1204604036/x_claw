"""Canonical Markdown files, guarded edits, version history and replayable writes."""
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import time

from x_claw.persona.schema import DEFAULTS, FIELDS, FILENAMES, digest, parse_document, prompt_text, render_document, allowed_field, validate_fields


class PersonaConflict(ValueError):
    pass


class PersonaStore:
    def __init__(self, root, sessions, *, max_prompt_bytes=1500, max_file_bytes=8192, prompts=None, prompt_fits=None):
        self.root = Path(root).resolve()
        self.sessions = sessions
        self._call = sessions._call
        self.max_prompt_bytes, self.max_file_bytes, self.prompts = max_prompt_bytes, max_file_bytes, prompts
        self.prompt_fits = prompt_fits
        self._lock = asyncio.Lock()
        self._last_good = {}
        self._seeded = set()

    def _path(self, document):
        if document not in FILENAMES:
            raise ValueError('Unknown persona document')
        path = self.root / FILENAMES[document]
        if path.is_symlink():
            raise ValueError('Profile symlinks are not allowed')
        return path

    def _read(self, document):
        path = self._path(document)
        if path.stat().st_size > self.max_file_bytes:
            raise ValueError('Profile exceeds file size limit')
        return path.read_text(encoding='utf-8')

    def _disk_revision(self, document):
        try:
            return digest(self._read(document))
        except (OSError, ValueError, UnicodeError):
            path = self._path(document)
            try:
                stat = path.stat()
            except FileNotFoundError:
                return None
            return f'unreadable:{stat.st_size}:{stat.st_mtime_ns}'

    def _write(self, document, raw):
        path = self._path(document)
        descriptor, temporary = tempfile.mkstemp(prefix='.persona-', dir=self.root)
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def _validate_pair(self, snapshot):
        text = prompt_text(snapshot, self.prompts)
        fits = self.prompt_fits(text) if self.prompt_fits else len(text.encode('utf-8')) + 64 <= self.max_prompt_bytes
        if not fits:
            raise ValueError('Profile exceeds model input budget; shorten the profile or increase its budget')

    def _history(self, db, document, raw, source):
        last = db.execute('SELECT revision FROM persona_history WHERE document=? ORDER BY id DESC LIMIT 1', (document,)).fetchone()
        if last and last['revision'] == digest(raw):
            return
        db.execute('INSERT INTO persona_history(document,revision,raw,source,created_at) VALUES (?,?,?,?,?)',
                   (document, digest(raw), raw, source, time.time()))
        db.execute('DELETE FROM persona_history WHERE document=? AND id NOT IN (SELECT id FROM persona_history WHERE document=? ORDER BY id DESC LIMIT 20)', (document, document))

    def _fallback(self, db, document):
        if document in self._last_good:
            return deepcopy(self._last_good[document])
        for row in db.execute('SELECT raw FROM persona_history WHERE document=? ORDER BY id DESC', (document,)):
            try:
                return {**parse_document(document, row['raw'], self.max_file_bytes), 'raw': row['raw']}
            except ValueError:
                continue
        raw = render_document(document, *DEFAULTS[document])
        return {**parse_document(document, raw), 'raw': raw}

    def _sync_fields(self, db, document, fields, *, manual, source_at, job_id=None, force=False):
        known = {row['field']: row for row in db.execute('SELECT * FROM persona_fields WHERE document=?', (document,))}
        for field in set(known) | set(fields):
            hashed = digest(fields[field]) if field in fields else ''
            old = known.get(field)
            if old and old['value_hash'] == hashed and not force:
                continue
            effective_manual, effective_source, effective_job = manual, source_at, job_id
            if job_id and old and old['source_at'] > source_at and old['last_job_id'] != job_id:
                effective_manual, effective_source, effective_job = True, time.time(), None
            db.execute('INSERT OR REPLACE INTO persona_fields VALUES (?,?,?,?,?,?,?)',
                       (document, field, hashed, effective_source, int(effective_manual), int(field not in fields), effective_job))

    def _refresh(self, db):
        documents, errors, valid = {}, [], {}
        for name in FIELDS:
            try:
                raw = self._read(name)
                documents[name] = {**parse_document(name, raw, self.max_file_bytes), 'raw': raw}
                valid[name] = raw
            except (ValueError, OSError, UnicodeError) as exc:
                errors.append({'document': name, 'error': str(exc)})
                documents[name] = self._fallback(db, name)
        try:
            self._validate_pair(documents)
        except ValueError as exc:
            errors.append({'document': 'all', 'error': str(exc)})
            documents = {name: self._fallback(db, name) for name in FIELDS}
            # Config changes may make historical profiles too large as well.
            try:
                self._validate_pair(documents)
            except ValueError:
                documents = {name: {**parse_document(name, render_document(name, *DEFAULTS[name])), 'raw': render_document(name, *DEFAULTS[name])} for name in FIELDS}
            valid = {}
        for name, raw in valid.items():
            owner = self._pending_owner(db, name, digest(raw))
            if owner is None:
                self._sync_fields(db, name, documents[name]['fields'], manual=name not in self._seeded,
                                  source_at=0 if name in self._seeded else time.time())
            else:
                self._sync_fields(db, name, documents[name]['fields'], manual=False, source_at=owner['source_at'], job_id=owner['id'])
            self._history(db, name, raw, 'default' if name in self._seeded else 'file')
        self._seeded.clear()
        for name in FIELDS:
            documents[name]['protected_fields'] = [row['field'] for row in db.execute('SELECT field FROM persona_fields WHERE document=? AND (manual=1 OR deleted=1)', (name,))]
            documents[name]['managed_fields'] = [row['field'] for row in db.execute('SELECT field FROM persona_fields WHERE document=?', (name,))]
        self._last_good = deepcopy(documents)
        return {**documents, 'errors': errors}

    async def initialize(self):
        def seed(db):
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            for name in FIELDS:
                try:
                    path = self._path(name)
                except ValueError:
                    continue
                if not path.exists():
                    try:
                        with path.open('x', encoding='utf-8') as stream:
                            stream.write(render_document(name, *DEFAULTS[name]))
                        path.chmod(0o600)
                        self._seeded.add(name)
                    except FileExistsError:
                        pass
            return self._refresh(db)
        async with self._lock:
            await self._call(seed)

    async def snapshot(self):
        async with self._lock:
            return await self._call(self._refresh)

    async def inspect(self):
        async with self._lock:
            def inspect(db):
                snapshot = self._refresh(db)
                for name in FIELDS:
                    sources = {}
                    rows = db.execute('''
                        SELECT f.*, j.session_id, j.user_text
                        FROM persona_fields f LEFT JOIN persona_jobs j ON j.id=f.last_job_id
                        WHERE f.document=?
                    ''', (name,))
                    for row in rows:
                        value = snapshot[name]['fields'].get(row['field'])
                        if value is None or digest(value) != row['value_hash']:
                            continue
                        kind = ('conversation' if row['session_id'] else
                                'unknown' if row['last_job_id'] else
                                'default' if row['source_at'] == 0 else 'file')
                        sources[row['field']] = {
                            'kind': kind, 'source_at': row['source_at'],
                            'session_id': row['session_id'], 'user_text': row['user_text'],
                        }
                    snapshot[name]['field_sources'] = sources
                    try:
                        raw = self._read(name)
                        snapshot[name].update(raw=raw, revision=digest(raw))
                    except (OSError, ValueError, UnicodeError):
                        # Missing or oversized files can still be replaced through the editor.
                        try:
                            revision = self._disk_revision(name)
                        except (ValueError, OSError):
                            revision = None
                        snapshot[name].update(raw='', revision=revision)
                return snapshot
            return await self._call(inspect)

    async def update(self, document, raw, *, expected_revision):
        parsed = parse_document(document, raw, self.max_file_bytes)
        async with self._lock:
            def update(db):
                db.execute('BEGIN IMMEDIATE')
                snapshot = self._refresh(db)
                current = self._disk_revision(document)
                if current != expected_revision:
                    raise PersonaConflict('Profile changed; refresh before saving')
                snapshot[document] = {**parsed, 'raw': raw}
                self._validate_pair(snapshot)
                self._write(document, raw)
                self._sync_fields(db, document, parsed['fields'], manual=True, source_at=time.time(), force=True)
                self._history(db, document, raw, 'manual')
                return self._refresh(db)[document]
            return await self._call(update)

    async def history(self, document):
        self._path(document)
        return await self._call(lambda db: [dict(row) for row in db.execute('SELECT * FROM persona_history WHERE document=? ORDER BY id DESC', (document,))])

    async def restore(self, document, history_id, *, expected_revision):
        history = await self.history(document)
        row = next((row for row in history if row['id'] == history_id), None)
        if row is None:
            raise KeyError('Profile version not found')
        return await self.update(document, row['raw'], expected_revision=expected_revision)

    async def unlock(self, document, fields, *, expected_revision):
        if document not in FIELDS or not fields or any(not allowed_field(document, field) for field in fields):
            raise ValueError('Unknown profile field')
        async with self._lock:
            def unlock(db):
                db.execute('BEGIN IMMEDIATE')
                snapshot = self._refresh(db)
                if digest(self._read(document)) != expected_revision:
                    raise PersonaConflict('Profile changed; refresh before unlocking')
                for field in fields:
                    value = snapshot[document]['fields'].get(field)
                    db.execute('INSERT OR REPLACE INTO persona_fields VALUES (?,?,?,?,0,0,NULL)',
                               (document, field, digest(value) if value is not None else '', time.time()))
                return self._refresh(db)[document]
            return await self._call(unlock)

    @staticmethod
    def _valid_job(db, job):
        return db.execute("SELECT * FROM persona_jobs WHERE id=? AND claim_token=? AND status='running' AND lease_until>?",
                          (job['id'], job['claim_token'], time.time())).fetchone()

    @staticmethod
    def _pending_owner(db, document, revision):
        for row in db.execute("SELECT id,source_at,plan_json FROM persona_jobs WHERE plan_json IS NOT NULL AND status IN ('pending','running') ORDER BY source_at DESC"):
            target = json.loads(row['plan_json'])['documents'].get(document)
            if target and target['target_revision'] == revision:
                return row
        return None

    async def prepare(self, job, changes, snapshot):
        """Persist the full intent before touching files, including old and target hashes."""
        async with self._lock:
            def prepare(db):
                db.execute('BEGIN IMMEDIATE')
                if self._valid_job(db, job) is None:
                    return None
                fresh = self._refresh(db)
                documents, skipped = {}, []
                for change in changes:
                    name, field = change['document'], change['field']
                    if not allowed_field(name, field):
                        continue
                    if change['operation'] == 'set':
                        validate_fields(name, {field: change['value']})
                    state = db.execute('SELECT * FROM persona_fields WHERE document=? AND field=?', (name, field)).fetchone()
                    if fresh[name]['revision'] != snapshot[name]['revision'] or any(error['document'] in {name, 'all'} for error in fresh['errors']):
                        skipped.append(f'{name}.{field}:changed')
                        continue
                    if state and (state['source_at'] > job['source_at'] or (change['operation'] == 'set' and (state['manual'] or state['deleted']))):
                        skipped.append(f'{name}.{field}:protected')
                        continue
                    target = documents.setdefault(name, {'base_revision': fresh[name]['revision'],
                                                          'fields': dict(fresh[name]['fields']), 'notes': fresh[name]['notes'], 'changed': []})
                    if change['operation'] == 'delete':
                        target['fields'].pop(field, None)
                    else:
                        target['fields'][field] = change['value']
                    target['changed'].append(field)
                pair = deepcopy(fresh)
                for name, target in documents.items():
                    raw = render_document(name, target['fields'], target['notes'])
                    pair[name] = parse_document(name, raw, self.max_file_bytes)
                    target.update(raw=raw, target_revision=digest(raw))
                self._validate_pair(pair)
                plan = {'documents': documents, 'skipped': skipped}
                db.execute('UPDATE persona_jobs SET plan_json=? WHERE id=? AND claim_token=?', (json.dumps(plan, ensure_ascii=False), job['id'], job['claim_token']))
                return plan
            return await self._call(prepare)

    async def apply_plan(self, job):
        async with self._lock:
            def apply(db):
                db.execute('BEGIN IMMEDIATE')
                current = self._valid_job(db, job)
                if current is None or not current['plan_json']:
                    return None
                plan = json.loads(current['plan_json'])
                documents = plan['documents']
                pair = {}
                for name in FIELDS:
                    try:
                        raw = self._read(name)
                        pair[name] = parse_document(name, raw, self.max_file_bytes)
                    except (OSError, ValueError, UnicodeError):
                        return self._finish(db, job, {'outcome': 'stale', 'reason': 'profile file changed or invalid'})
                    if name in documents:
                        target = documents[name]
                        if digest(raw) not in {target['base_revision'], target['target_revision']}:
                            return self._finish(db, job, {'outcome': 'stale', 'reason': 'profile file changed'})
                        for field in target['changed']:
                            state = db.execute('SELECT * FROM persona_fields WHERE document=? AND field=?', (name, field)).fetchone()
                            if state and state['last_job_id'] != job['id'] and (state['source_at'] > job['source_at'] or (field in target['fields'] and (state['manual'] or state['deleted']))):
                                return self._finish(db, job, {'outcome': 'stale', 'reason': 'profile field changed or protected'})
                        pair[name] = parse_document(name, target['raw'], self.max_file_bytes)
                self._validate_pair(pair)
                for name, target in documents.items():
                    if digest(self._read(name)) != target['target_revision']:
                        self._write(name, target['raw'])
                    for field in target['changed']:
                        value = target['fields'].get(field)
                        db.execute('INSERT OR REPLACE INTO persona_fields VALUES (?,?,?,?,?,?,?)',
                                   (name, field, digest(value) if value is not None else '', job['source_at'], 0, int(value is None), job['id']))
                    self._history(db, name, target['raw'], 'conversation')
                result = {'outcome': 'applied' if documents else 'no_changes', 'updated': {name: target['changed'] for name, target in documents.items()}, 'skipped': plan['skipped']}
                # The plan remains persisted until this transaction commits. A crash
                # after os.replace is safe: a replay recognizes target_revision.
                return self._finish(db, job, result)
            return await self._call(apply)

    @staticmethod
    def _finish(db, job, result):
        db.execute("UPDATE persona_jobs SET status='succeeded',result_json=?,plan_json=NULL,error=NULL,lease_until=NULL,finished_at=? WHERE id=? AND claim_token=?",
                   (json.dumps(result, ensure_ascii=False), time.time(), job['id'], job['claim_token']))
        return result
