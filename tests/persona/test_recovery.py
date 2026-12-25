"""Independent review regressions: manual protection and journal recovery."""
import asyncio
import tempfile
from pathlib import Path
from unittest.mock import patch

from tests.config.loader import load_test_settings
from x_claw.memory.store import SessionStore
from x_claw.persona.jobs import PersonaJobs
from x_claw.persona.store import PersonaStore
from x_claw.persona.worker import PersonaWorker


async def check_persona_recovery():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        sessions = SessionStore(root / 'sessions.db')
        await sessions.initialize()
        store = PersonaStore(root / 'persona', sessions, max_prompt_bytes=2000)
        await store.initialize()
        sid = (await sessions.create_session())['session_id']
        async def prepare(key, field, value):
            req = await sessions.begin_request(sid, key)
            await sessions.complete(sid, req['id'], key, '我叫小林', 'ollama', {'content': '收到'}, persona_job=True)
            claim = await PersonaJobs(store).claim(30, req['id'])
            await store.prepare(claim, [{'document': 'user', 'field': field, 'operation': 'set', 'value': value}], await store.snapshot())
            return claim
        # Manual saves must retain protection even when their bytes equal a pending target.
        claim = await prepare('same-target', 'preferred_name', '小林')
        plan = (await PersonaJobs(store).get(claim['id']))['plan']
        before = await store.snapshot()
        await store.update('user', plan['documents']['user']['raw'], expected_revision=before['user']['revision'])
        await store.apply_plan(claim)
        assert 'preferred_name' in (await store.snapshot())['user']['protected_fields']
        # A journaled third-attempt write must remain retryable, without another model call.
        claim = await prepare('third-attempt', 'occupation', '程序员')
        await sessions._call(lambda db: db.execute("UPDATE persona_jobs SET attempts=2,status='pending',available_at=0 WHERE id=?", (claim['id'],)))
        worker = PersonaWorker(store, object(), load_test_settings({}))
        with patch.object(store, '_write', side_effect=OSError('temporary disk failure')):
            await worker.process_once(claim['id'])
        row = await PersonaJobs(store).get(claim['id'])
        assert row['status'] == 'pending' and row['plan'], 'third-attempt IO error permanently stranded the journal'
        await sessions._call(lambda db: db.execute('UPDATE persona_jobs SET available_at=0 WHERE id=?', (claim['id'],)))
        await worker.process_once(claim['id'])
        assert (await PersonaJobs(store).get(claim['id']))['status'] == 'succeeded'
        assert (await store.snapshot())['user']['fields']['occupation'] == '程序员'
        # A symlink is rejected as a profile, but cannot prevent the application starting.
        another = root / 'another'
        another.mkdir()
        target = root / 'untouched.txt'
        target.write_text('private file')
        try:
            (another / 'USER.md').symlink_to(target)
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 1314:
                raise
            print('persona/recovery: symlink check skipped (Windows symlink privilege unavailable)')
        else:
            fallback = PersonaStore(another, sessions, max_prompt_bytes=2000)
            await fallback.initialize()
            assert (await fallback.snapshot())['errors']
            assert target.read_text() == 'private file'
    print('persona/recovery: ok')


if __name__ == '__main__':
    asyncio.run(check_persona_recovery())
