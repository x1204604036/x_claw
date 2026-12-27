"""Unified inference, extension protections and replay across both sinks."""
import asyncio
import json
import tempfile
from pathlib import Path

from tests.config.loader import load_test_settings
from x_claw.memory.store import SessionStore
from x_claw.memory.long_term import LongTermMemoryStore
from x_claw.persona.store import PersonaStore
from x_claw.persona.schema import parse_document, render_document


async def check_unified():
    from x_claw.memory.unified import UnifiedExtractor
    class NoCalls:
        async def chat(self, *args, **kwargs):
            raise AssertionError('A pure profile lookup must not invoke the learning model')
    assert await UnifiedExtractor(NoCalls(), load_test_settings({})).extract(
        'ollama', '我叫什么名字？你叫什么名字？', [], None) == {'changes': [], 'memories': []}
    assert await UnifiedExtractor(NoCalls(), load_test_settings({})).extract(
        'ollama', '你的名称和主要职责是什么？', [], None) == {'changes': [], 'memories': []}
    await check_malformed_response_retry()
    raw = render_document('user', {'preferred_name': '小林', 'extra.expertise': '编程初学者'}, '保留正文')
    assert 'extensions:' in raw
    assert parse_document('user', raw)['fields']['extra.expertise'] == '编程初学者'
    from x_claw.memory.unified import UnifiedExtractor
    from x_claw.memory.worker import MemoryWorker
    settings = load_test_settings({})
    class Models:
        calls = 0
        async def chat(self, model, messages, **options):
            self.calls += 1
            return {'content': json.dumps({
                'changes': [
                    dict(document='user', field='location', operation='set', value='杭州', evidence='常住杭州'),
                    dict(document='user', field='extra.expertise', operation='set', value='编程初学者', evidence='编程初学者'),
                    dict(document='soul', field='extra.collaboration', operation='set', value='执行前说明计划', evidence='以后你执行前说明计划'),
                ],
                'memories': [
                    dict(category='fact', key='location', content='常住杭州', evidence='常住杭州'),
                    dict(category='goal', key='rust', content='长期学习 Rust', evidence='长期学习 Rust'),
                    dict(category='preference', key='temporary', content='回答简短', evidence='今天回答简短'),
                ]}, ensure_ascii=False)}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        sessions = SessionStore(root / 'db.sqlite')
        memories = LongTermMemoryStore(sessions.path)
        await sessions.initialize()
        await memories.initialize()
        persona = PersonaStore(root / 'persona', sessions, max_prompt_bytes=8000)
        await persona.initialize()
        models = Models()
        extractor = UnifiedExtractor(models, settings)
        from x_claw.persona.extractor import PersonaExtractor
        from x_claw.persona.jobs import PersonaJobs
        result = await extractor.extract('ollama', '常住杭州', [], await persona.snapshot())
        assert result['changes'][0]['field'] == 'location'  # no keyword gate
        text = '常住杭州，编程初学者；以后你执行前说明计划；长期学习 Rust；今天回答简短'
        worker = MemoryWorker(memories, extractor, settings, persona=persona)
        sid = (await sessions.create_session())['session_id']
        request = await sessions.begin_request(sid, 'one')
        reply = await sessions.complete(sid, request['id'], 'one', text, 'ollama', {'content': '收到'}, memory_job=True, persona_job=True)
        await memories._call(lambda db: db.execute('UPDATE memory_jobs SET attempts=2 WHERE id=?', (reply['memory_job_id'],)))
        before = models.calls
        original_apply = memories.apply_candidates
        async def fail_once(*args, **kwargs):
            raise OSError('simulated memory commit failure')
        memories.apply_candidates = fail_once
        await worker.process_once(reply['memory_job_id'])
        snapshot = await persona.snapshot()
        assert snapshot['user']['fields']['location'] == '杭州'
        assert snapshot['user']['fields']['extra.expertise'] == '编程初学者'
        assert snapshot['soul']['fields']['extra.collaboration'] == '执行前说明计划'
        memories.apply_candidates = original_apply
        # Simulate process restart after the final model attempt; journal replay remains allowed.
        worker = MemoryWorker(memories, UnifiedExtractor(models, settings), settings, persona=persona)
        await memories._call(lambda db: db.execute('UPDATE memory_jobs SET available_at=0'))
        await worker.process_once(reply['memory_job_id'])
        assert models.calls == before + 1, 'retry must reuse extraction'
        assert (await worker.jobs.get(reply['memory_job_id']))['attempts'] == 4
        rows = await memories.list('local')
        assert len(rows) == 1 and rows[0]['memory_key'] == 'rust', rows
        assert (await worker.jobs.get(reply['memory_job_id']))['status'] == 'succeeded'
        # No standalone profile worker may claim the new unified branch.
        request = await sessions.begin_request(sid, 'two')
        second = await sessions.complete(sid, request['id'], 'two', text, 'ollama', {'content': '收到'}, memory_job=True, persona_job=True)
        assert await PersonaJobs(persona).claim(60) is None
        # A profile budget error is reported on that branch; searchable memory still completes.
        original_prepare = persona.prepare
        async def reject_budget(*args, **kwargs):
            raise ValueError('Profile exceeds model input budget')
        persona.prepare = reject_budget
        await worker.process_once(second['memory_job_id'])
        assert (await PersonaJobs(persona).get(second['persona_job_id']))['status'] == 'failed'
        assert (await worker.jobs.get(second['memory_job_id']))['status'] == 'succeeded'
        persona.prepare = original_prepare
        # Disabled profile extraction still makes one normal long-term decision.
        without_profile = await extractor.extract('ollama', text, [], None)
        assert without_profile['changes'] == []
        assert any(item['key'] == 'rust' for item in without_profile['memories'])
        # Extension deletion requires explicit evidence, and SOUL cannot evolve from user facts.
        deletion = dict(document='user', field='extra.expertise', operation='delete', value=None, evidence='忘记我的编程水平')
        assert PersonaExtractor.validate({'changes': [deletion]}, deletion['evidence']) == [deletion]
        implicit = dict(document='soul', field='extra.style', operation='set', value='简洁', evidence='我喜欢简洁')
        assert PersonaExtractor.validate({'changes': [implicit]}, implicit['evidence']) == []
        snapshot = await persona.snapshot()
        user = snapshot['user']
        await persona.update('user', render_document('user', {**user['fields'], 'extra.expertise': '手动资料'}), expected_revision=user['revision'])
        user = (await persona.snapshot())['user']
        assert 'extra.expertise' in user['protected_fields']
        await persona.unlock('user', ['extra.expertise'], expected_revision=user['revision'])
        assert 'extra.expertise' not in (await persona.snapshot())['user']['protected_fields']
        # Deleted extension topics remain protected against automatic recreation.
        user = (await persona.snapshot())['user']
        await persona.update('user', render_document('user', {'location': '杭州'}), expected_revision=user['revision'])
        third_request = await sessions.begin_request(sid, 'three')
        third = await sessions.complete(sid, third_request['id'], 'three', text, 'ollama', {'content': '收到'}, memory_job=True, persona_job=True)
        await worker.process_once(third['memory_job_id'])
        assert 'extra.expertise' not in (await persona.snapshot())['user']['fields']
    print('unified extraction: ok')


async def check_malformed_response_retry():
    """Malformed model output must retry, never become a durable empty extraction."""
    from x_claw.memory.unified import UnifiedExtractor
    from x_claw.memory.worker import MemoryWorker
    from x_claw.persona.jobs import PersonaJobs
    from x_claw.persona.extractor import PersonaExtractor

    text = '你叫小飞熊，我叫Hunter，是一名程序员，最近正在尝试换工作'
    class Models:
        payload = {}
        async def chat(self, model, messages, **options):
            return {'content': json.dumps(self.payload, ensure_ascii=False)}

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        sessions = SessionStore(root / 'sessions.db')
        await sessions.initialize()
        memories = LongTermMemoryStore(sessions.path)
        await memories.initialize()
        persona = PersonaStore(root / 'persona', sessions, max_prompt_bytes=8000)
        await persona.initialize()
        models = Models()
        settings = load_test_settings({})
        extractor = UnifiedExtractor(models, settings)
        worker = MemoryWorker(memories, extractor, settings, persona=persona)
        sid = (await sessions.create_session())['session_id']

        async def record(key):
            request = await sessions.begin_request(sid, key)
            return await sessions.complete(sid, request['id'], key, text, 'ollama',
                                           {'content': '收到'}, memory_job=True, persona_job=True)

        reply = await record('recover')
        job_id = reply['memory_job_id']
        # The first object has no evidence; the remaining entries reproduce the
        # flat strings in the production model response.
        models.payload = {'changes': [dict(document='user', field='occupation', operation='set',
                                          value='程序员'), 'document', 'soul', 'field', 'name']}
        await worker.process_once(job_id)
        job = await worker.jobs.get(job_id)
        assert job['status'] == 'pending', job
        assert (await PersonaJobs(persona).get(job_id))['status'] == 'pending'
        saved = await memories._call(lambda db: db.execute(
            'SELECT extraction_json FROM memory_jobs WHERE id=?', (job_id,)).fetchone()[0])
        assert saved is None, 'invalid output must not prevent a fresh model attempt'

        # Standalone extraction must reject the same malformed response too.
        try:
            await PersonaExtractor(models, settings).extract('ollama', text, await persona.snapshot())
        except ValueError:
            pass
        else:
            raise AssertionError('standalone extraction accepted a malformed change')

        models.payload = {'changes': [
            dict(document='soul', field='name', operation='set', value='小飞熊', evidence='你叫小飞熊'),
            dict(document='user', field='preferred_name', operation='set', value='Hunter', evidence='我叫Hunter'),
            dict(document='user', field='occupation', operation='set', value='程序员', evidence='是一名程序员'),
        ], 'memories': [dict(category='goal', key='职业目标', content='最近正在尝试换工作',
                             scope='personal', target_memory_id=None, evidence='最近正在尝试换工作')]}
        await memories._call(lambda db: db.execute('UPDATE memory_jobs SET available_at=0 WHERE id=?', (job_id,)))
        await worker.process_once(job_id)
        snapshot = await persona.snapshot()
        assert snapshot['user']['fields'] == {'preferred_name': 'Hunter', 'occupation': '程序员'}
        assert snapshot['soul']['fields']['name'] == '小飞熊'
        assert (await worker.jobs.get(job_id))['status'] == 'succeeded'
        assert (await memories.list('local'))[0]['content'] == '最近正在尝试换工作'

        # Clearing retains deletion protection; explicitly unlocking allows a
        # new conversation to relearn the deleted fields without restoring files.
        for name in ('user', 'soul'):
            await persona.update(name, render_document(name, {}), expected_revision=snapshot[name]['revision'])
            cleared = (await persona.snapshot())[name]
            assert cleared['protected_fields']
            await persona.unlock(name, cleared['protected_fields'], expected_revision=cleared['revision'])
        reply = await record('relearn')
        await worker.process_once(reply['memory_job_id'])
        snapshot = await persona.snapshot()
        assert snapshot['user']['fields']['preferred_name'] == 'Hunter'
        assert snapshot['soul']['fields']['name'] == '小飞熊'

        # Bad memory entries must also retry, with a bounded terminal failure.
        reply = await record('fail')
        models.payload = {'changes': [], 'memories': ['not a memory object']}
        for _ in range(3):
            await memories._call(lambda db: db.execute('UPDATE memory_jobs SET available_at=0'))
            await worker.process_once(reply['memory_job_id'])
        assert (await worker.jobs.get(reply['memory_job_id']))['status'] == 'failed'
        assert (await PersonaJobs(persona).get(reply['persona_job_id']))['status'] == 'failed'


if __name__ == '__main__':
    asyncio.run(check_unified())
