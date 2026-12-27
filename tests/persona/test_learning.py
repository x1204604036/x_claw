"""Only explicit, evidenced profile edits may become persistent settings."""
import asyncio
import json
import tempfile
from pathlib import Path

from tests.config.loader import load_test_settings
from x_claw.memory.store import SessionStore


async def check_persona_learning():
    from x_claw.persona.store import PersonaStore
    from x_claw.persona.extractor import PersonaExtractor
    from x_claw.persona.worker import PersonaWorker
    from x_claw.persona.jobs import PersonaJobs
    from x_claw.persona.schema import render_document
    with tempfile.TemporaryDirectory() as directory:
        sessions = SessionStore(Path(directory) / 'sessions.db')
        await sessions.initialize()
        store = PersonaStore(Path(directory) / 'persona', sessions, max_prompt_bytes=2400)
        await store.initialize()
        settings = load_test_settings({})
        class Models:
            changes = []
            async def chat(self, model, messages, **options):
                return {'content': json.dumps({'changes': self.changes}, ensure_ascii=False)}
        models = Models()
        extractor = PersonaExtractor(models, settings)
        snapshot = await store.snapshot()
        models.changes = [dict(document='user', field='preferred_name', operation='set', value='小林', evidence='我叫小林')]
        assert len(await extractor.extract('ollama', '我叫小林', snapshot)) == 1
        models.changes = [dict(document='user', field='preferred_name', operation='set', value='Hunter', evidence='我叫 Hunter')]
        changes = await extractor.extract('ollama', '我叫Hunter', snapshot)
        assert len(changes) == 1 and changes[0]['evidence'] == '我叫Hunter', changes
        # Whitespace repair must not remove a negation or hypothetical qualifier.
        assert await extractor.extract('ollama', '我不是叫Hunter', snapshot) == []
        models.changes[0]['evidence'] = '假如 我叫 Hunter'
        assert await extractor.extract('ollama', '假如我叫Hunter', snapshot) == []
        models.changes = [dict(document='user', field='preferred_name', operation='set', value='Nova', evidence='我叫Nova')]
        assert await extractor.extract('ollama', '假如我叫Nova，你觉得这个名字好听吗？', snapshot) == []
        models.changes = [dict(document='soul', field='name', operation='set', value='临时熊', evidence='你叫临时熊')]
        assert await extractor.extract('ollama', '这次你叫临时熊', snapshot) == []
        models.changes = [dict(document='user', field='preferred_name', operation='set', value='Hunter', evidence='我叫Hunter')]
        assert len(await extractor.extract('ollama', '我叫Hunter，今天请回答简短', snapshot)) == 1
        assert len(await extractor.extract('ollama', '我叫Hunter，你叫什么名字？', snapshot)) == 1
        models.changes = [dict(document='user', field='preferred_name', operation='delete', value=None,
                               evidence='我叫Mira，以后请叫我Mira')]
        try:
            await extractor.extract('ollama', '更正一下，我叫Mira，以后请叫我Mira', snapshot)
        except ValueError:
            pass
        else:
            raise AssertionError('a correction mislabeled as deletion must retry')
        for field in ('extra.name', 'extra', 'unknown'):
            models.changes = [dict(document='soul', field=field, operation='set', value='小飞熊', evidence='你叫小飞熊')]
            try:
                await extractor.extract('ollama', '你叫小飞熊', snapshot)
            except ValueError:
                pass
            else:
                raise AssertionError(f'invalid automatic field {field} must retry, not bypass the canonical name')
        for text, change in [
            ('这次你叫小爪', dict(document='soul', field='name', operation='set', value='小爪', evidence='这次你叫小爪')),
            ('我叫小林吗？', dict(document='user', field='preferred_name', operation='set', value='小林', evidence='我叫小林吗？')),
            ('假如我叫小林', dict(document='user', field='preferred_name', operation='set', value='小林', evidence='假如我叫小林')),
            ('你好', dict(document='user', field='preferred_name', operation='set', value='小林', evidence='我叫小林')),
            ('我喜欢简洁', dict(document='soul', field='tone', operation='set', value='简洁', evidence='我喜欢简洁')),
            ('这份报告使用中文', dict(document='user', field='language', operation='set', value='zh-CN', evidence='这份报告使用中文')),
            ('回答用中文', dict(document='user', field='language', operation='set', value='zh-CN', evidence='回答用中文')),
        ]:
            models.changes = [change]
            assert await extractor.extract('ollama', text, snapshot) == [], text
        models.changes = [dict(document='soul', field='name', operation='set', value='小爪', evidence='以后你叫小爪')]
        assert len(await extractor.extract('ollama', '以后你叫小爪', snapshot)) == 1
        models.changes = [dict(document='soul', field='role', operation='set', value='编程助手', evidence='以后你当我的编程助手')]
        assert len(await extractor.extract('ollama', '以后你当我的编程助手', snapshot)) == 1
        models.changes = [dict(document='soul', field='name', operation='set', value='小爪', evidence='以后你叫小爪')]
        worker = PersonaWorker(store, extractor, settings)
        jobs = PersonaJobs(store)
        session = (await sessions.create_session())['session_id']
        async def record(key, text):
            request = await sessions.begin_request(session, key)
            result = await sessions.complete(session, request['id'], key, text, 'ollama', {'content': '收到'}, persona_job=True)
            return result['persona_job_id']
        first = await record('first', '以后你叫小爪')
        await worker.process_once(first)
        assert (await store.snapshot())['soul']['fields']['name'] == '小爪'
        assert (await jobs.get(first))['status'] == 'succeeded'
        assert not await worker.process_once(first)
        # Manual changes made while a model is working must win.
        second = await record('second', '以后你叫小猫')
        claim = await jobs.claim(30, second)
        old = await store.snapshot()
        await store.update('soul', render_document('soul', {'name': '手动名称'}, ''), expected_revision=old['soul']['revision'])
        changes = [dict(document='soul', field='name', operation='set', value='小猫', evidence='以后你叫小猫')]
        await store.prepare(claim, changes, old)
        await store.apply_plan(claim)
        assert (await store.snapshot())['soul']['fields']['name'] == '手动名称'
        # A staged write remains replayable if a worker dies after publishing the file.
        third = await record('third', '我叫小林')
        claim = await jobs.claim(30, third)
        fresh = await store.snapshot()
        changes = [dict(document='user', field='preferred_name', operation='set', value='小林', evidence='我叫小林')]
        await store.prepare(claim, changes, fresh)
        staged = await jobs.get(third)
        plan = staged['plan']
        (store.root / 'USER.md').write_text(plan['documents']['user']['raw'])
        assert (await store.apply_plan(claim))['outcome'] == 'applied'
        assert (await store.snapshot())['user']['fields']['preferred_name'] == '小林'
        assert 'preferred_name' not in (await store.snapshot())['user']['protected_fields']
        # Deleting a source session prevents an outstanding plan from writing files.
        fourth = await record('fourth', '我的职业是程序员')
        claim = await jobs.claim(30, fourth)
        await store.prepare(claim, [dict(document='user', field='occupation', operation='set', value='程序员', evidence='我的职业是程序员')], await store.snapshot())
        await sessions.delete_session(session)
        assert await store.apply_plan(claim) is None
        assert 'occupation' not in (await store.snapshot())['user']['fields']
        print('persona/learning: ok')


if __name__ == '__main__':
    asyncio.run(check_persona_learning())
