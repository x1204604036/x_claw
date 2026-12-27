"""Files stay canonical; editing, corruption and budgets must be observable."""
import asyncio
import tempfile
from pathlib import Path

from x_claw.memory.store import SessionStore


async def check_persona_store():
    from x_claw.persona.store import PersonaStore
    from x_claw.persona.schema import render_document
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        sessions = SessionStore(root / 'sessions.db')
        await sessions.initialize()
        store = PersonaStore(root / 'persona', sessions, max_prompt_bytes=2000)
        await store.initialize()
        snapshot = await store.snapshot()
        assert snapshot['user']['fields'] == {}
        assert snapshot['soul']['fields']['name'] == 'XClaw'
        assert (root / 'persona/USER.md').is_file()
        raw = render_document('user', {'preferred_name': '小林', 'language': 'zh-CN'}, '使用 Python 开发。')
        first = await store.update('user', raw, expected_revision=snapshot['user']['revision'])
        assert first['fields']['preferred_name'] == '小林'
        assert 'preferred_name' in first['protected_fields']
        await store.unlock('user', ['preferred_name'], expected_revision=first['revision'])
        assert 'preferred_name' not in (await store.snapshot())['user']['protected_fields']
        try:
            await store.update('user', raw, expected_revision=snapshot['user']['revision'])
        except ValueError:
            pass
        else:
            raise AssertionError('stale editor overwrote the current profile')
        # Re-loading uses edited files; a malformed edit falls back without repairing the file.
        valid_raw = render_document('user', {'preferred_name': '小李'}, '')
        (root / 'persona/USER.md').write_text(valid_raw)
        assert (await store.snapshot())['user']['fields']['preferred_name'] == '小李'
        source = (await store.inspect())['user']['field_sources']['preferred_name']
        assert source['kind'] == 'file' and source['source_at'] > 0
        (root / 'persona/USER.md').write_text('---\nbad: [\n---\n')
        damaged = await store.snapshot()
        assert damaged['user']['fields']['preferred_name'] == '小李' and damaged['errors']
        assert (root / 'persona/USER.md').read_text() == '---\nbad: [\n---\n'
        inspected = await store.inspect()
        assert inspected['user']['raw'] == '---\nbad: [\n---\n'
        await store.update('user', valid_raw, expected_revision=inspected['user']['revision'])
        current = (await store.snapshot())['user']
        versions = await store.history('user')
        assert len(versions) >= 2
        restored = await store.restore('user', versions[-1]['id'], expected_revision=current['revision'])
        assert restored['fields'] == {}, 'restoring the initial document did not clear fields'
        try:
            await store.update('soul', render_document('soul', {'name': 'x' * 200}, '很长' * 1500), expected_revision=(await store.snapshot())['soul']['revision'])
        except ValueError:
            pass
        else:
            raise AssertionError('oversized persona accepted')
        # Startup never overwrites a pre-existing document.
        restarted = PersonaStore(root / 'persona', sessions, max_prompt_bytes=2000)
        await restarted.initialize()
        assert (await restarted.snapshot())['user']['fields'] == {}
        print('persona/store: ok')


if __name__ == '__main__':
    asyncio.run(check_persona_store())
