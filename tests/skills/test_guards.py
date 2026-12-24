"""Boundary tests for learned writes, deleted sources, embeddings and config."""
import asyncio
import json
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from tests.config.loader import load_test_settings
from tests.skills.fixtures import listing_skill
from x_claw.memory.store import SessionStore
from x_claw.skills.jobs import SkillJobStore
from x_claw.skills.learner import SkillLearner
from x_claw.skills.retriever import SkillRetriever
from x_claw.skills.store import SkillStore
from x_claw.skills.worker import SkillWorker
from x_claw.tools.files import FileTools


async def check_skill_guards():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = load_test_settings({})
        sessions = SessionStore(root / 'sessions.db')
        await sessions.initialize()
        skills, tools = SkillStore(sessions), FileTools(root / 'tools')
        definition = listing_skill()
        row = await skills.save(definition, status='active')
        class Embedder:
            config = SimpleNamespace(base_url='http://embedding', model='test')
            fail = False
            async def embed(self, text):
                if self.fail:
                    raise TimeoutError()
                return [1.0, 0.0]
        embedder = Embedder()
        retriever = SkillRetriever(skills, tools, embedder)
        assert await retriever.index_once()
        assert (await retriever.search('show directory contents'))[0]['id'] == row['id'], 'semantic recall did not handle alternative phrasing'
        embedder.fail = True
        assert (await retriever.search('列出文件'))[0]['id'] == row['id'], 'embedding outage broke lexical lookup'
        await skills.save({**definition, 'fallback': '说明目录读取错误'}, skill_id=row['id'], expected_version=1, status='disabled')
        assert await retriever.search('列出文件') == []
        assert await skills.vectors(retriever.model_id) == {}, 'stale vector survived editing'
        await skills._call(lambda db: db.execute('DELETE FROM skills'))

        # Writes may be learned as a candidate; validation never replays a handler.
        write_skill = {**definition, 'name': 'save_text', 'description': '保存用户给定的文本', 'triggers': ['保存文本'],
                       'required_tools': ['write_file'], 'inputs': {'type': 'object', 'properties': {'path': {'type': 'string'}, 'content': {'type': 'string'}}, 'required': ['path', 'content']},
                       'instructions': ['从本轮请求取得文件路径和内容，调用 write_file。']}
        sid = (await sessions.create_session())['session_id']
        ids = []
        for index in range(3):
            request = await sessions.begin_request(sid, str(index))
            ids.append(request['id'])
            await sessions.complete(sid, request['id'], str(index), f'保存文本到 {index}.txt', 'ollama', {
                'content': '完成', 'tool_calls': [{'name': 'write_file', 'arguments': {'path': f'{index}.txt', 'content': 'text'}, 'result': '{"bytes":4}', 'status': 'succeeded'}]}, skill_job=True)
        class Models:
            delete_source = False
            async def chat(self, model, messages, **options):
                payload = json.loads(messages[1]['content'])
                if 'holdout' not in payload:
                    value = {'skill': write_skill, 'evidence_ids': [item['id'] for item in payload['training_experiences']]}
                else:
                    if self.delete_source:
                        await sessions.delete_session(sid)
                    value = {'approved': True, 'matches_holdout': True, 'parameterized': True, 'no_new_permissions': True, 'reason': '参数已抽象'}
                return {'content': json.dumps(value, ensure_ascii=False)}
        models = Models()
        worker = SkillWorker(skills, SkillLearner(skills, tools, models, settings), settings)
        await worker.process_once(ids[-1])
        learned = (await skills.list())[0]
        assert learned['status'] == 'candidate' and not learned['validation']['read_only']
        assert list((root / 'tools').iterdir()) == [], 'validation replayed a write operation'
        # Removing the source during model validation prevents the proposal from committing.
        await skills._call(lambda db: db.execute('DELETE FROM skills'))
        request = await sessions.begin_request(sid, 'fourth')
        await sessions.complete(sid, request['id'], 'fourth', '保存文本到 fourth.txt', 'ollama', {'content': '完成', 'tool_calls': [{'name': 'write_file', 'arguments': {'path': 'fourth.txt', 'content': 'text'}, 'result': '{"bytes":4}', 'status': 'succeeded'}]}, skill_job=True)
        models.delete_source = True
        await worker.process_once(request['id'])
        assert await skills.list() == [] and await skills.experiences() == []
        # Expiring raw experience must not remove a validated skill.
        manual = await skills.save(listing_skill(), status='active')
        session = (await sessions.create_session())['session_id']
        large_request = await sessions.begin_request(session, 'large-result')
        await sessions.complete(session, large_request['id'], 'large-result', '读取 report.txt', 'ollama', {
            'content': '已读取', 'tool_calls': [{'name': 'read_file', 'arguments': {'path': 'report.txt'},
            'result': json.dumps({'content': 'report ' * 1000}), 'status': 'succeeded'}]}, skill_job=True)
        large_evidence = await skills.experience(large_request['id'])
        assert SkillLearner(skills, tools, models, settings).signature(large_evidence) == ('read_file',), 'bounded result preview broke the evidence JSON'
        assert len(large_evidence['calls'][0]['result']) < 2500
        request = await sessions.begin_request(session, 'expire')
        await sessions.complete(session, request['id'], 'expire', '目录有什么', 'ollama', {'content': '列表', 'tool_calls': [{'name': 'list_files', 'arguments': {'path': '.'}, 'result': '{"files":[]}', 'status': 'succeeded'}]}, skill_job=True)
        await skills._call(lambda db: db.execute("UPDATE skill_jobs SET status='succeeded'"))
        await skills._call(lambda db: db.execute('UPDATE skill_experiences SET created_at=0'))
        await SkillJobStore(skills).cleanup(30)
        assert await skills.experiences() == [] and (await skills.get(manual['id']))['status'] == 'active'

        for kwargs in ({'skill_min_experiences': 2}, {'skill_timeout_seconds': 0}, {'skill_budget_ratio': .8}):
            try:
                replace(settings, **kwargs).validate()
            except ValueError:
                pass
            else:
                raise AssertionError(f'invalid settings accepted: {kwargs}')
    print('skills/guards: ok')


if __name__ == '__main__':
    asyncio.run(check_skill_guards())
