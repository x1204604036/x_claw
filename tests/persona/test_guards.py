"""Recovery and protection boundaries for profile files and pending updates."""
import asyncio
import tempfile
from dataclasses import replace
from pathlib import Path

from x_claw.memory.store import SessionStore
from x_claw.persona.jobs import PersonaJobs
from x_claw.persona.schema import render_document, covered_by_profile
from x_claw.persona.store import PersonaConflict, PersonaStore
from tests.config.loader import load_test_settings


async def check_persona_guards():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        sessions = SessionStore(root / 'sessions.db')
        await sessions.initialize()
        store = PersonaStore(root / 'persona', sessions, max_prompt_bytes=2000)
        await store.initialize()
        sid = (await sessions.create_session())['session_id']
        async def staged(key):
            request = await sessions.begin_request(sid, key)
            await sessions.complete(sid, request['id'], key, '我叫小林', 'ollama', {'content': '收到'}, persona_job=True)
            job = await PersonaJobs(store).claim(30, request['id'])
            await store.prepare(job, [{'document': 'user', 'field': 'preferred_name', 'operation': 'set', 'value': '小林'}], await store.snapshot())
            return job
        claim = await staged('old')
        current = await store.snapshot()
        await store.unlock('user', ['preferred_name'], expected_revision=current['user']['revision'])
        outcome = await store.apply_plan(claim)
        assert outcome['outcome'] == 'stale', 'pending plan ignored a newer field update fence'
        assert 'preferred_name' not in (await store.snapshot())['user']['fields']
        # A deletion still masks legacy profile memories after unlocking future updates.
        current = await store.snapshot()
        await store.update('user', render_document('user', {'preferred_name': '小林'}), expected_revision=current['user']['revision'])
        current = await store.snapshot()
        await store.update('user', render_document('user', {}), expected_revision=current['user']['revision'])
        current = await store.snapshot()
        await store.unlock('user', ['preferred_name'], expected_revision=current['user']['revision'])
        assert covered_by_profile({'memory_key': '我的名字', 'scope': 'personal'}, await store.snapshot()), 'unlocking resurrected a forgotten legacy name'
        # Even a malformed/oversized file needs a stable compare-and-set token.
        path = store.root / 'USER.md'
        path.write_text('x' * 9000)
        token = (await store.inspect())['user']['revision']
        path.write_text('y' * 9001)
        try:
            await store.update('user', render_document('user', {}), expected_revision=token)
        except PersonaConflict:
            pass
        else:
            raise AssertionError('stale editor replaced a changed oversized file')
        inspected = await store.inspect()
        await store.update('user', render_document('user', {}), expected_revision=inspected['user']['revision'])
        # A stale claimant cannot apply a plan after its lease expires.
        claim = await staged('lease')
        await sessions._call(lambda db: db.execute('UPDATE persona_jobs SET lease_until=0 WHERE id=?', (claim['id'],)))
        assert await store.apply_plan(claim) is None
        invalid = replace(load_test_settings({}), tool_root=root / 'workspace', persona_dir=root / 'workspace/skills/private')
        try:
            invalid.validate()
        except ValueError:
            pass
        else:
            raise AssertionError('profile directory inside readable skill assets was accepted')
    print('persona/guards: ok')


if __name__ == '__main__':
    asyncio.run(check_persona_guards())
