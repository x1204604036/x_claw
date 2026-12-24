"""Learning publishes ordinary file skills, never a second runtime skill store."""
import asyncio
import json
import tempfile
from dataclasses import replace
from pathlib import Path

from tests.config.loader import load_test_settings
from x_claw.memory.store import SessionStore
from x_claw.skills.filesystem import FileSkills
from x_claw.skills.learning_store import LearningStore
from x_claw.skills.learner import SkillLearner
from x_claw.skills.worker import SkillWorker
from x_claw.tools.files import FileTools


def definition():
    return dict(name='list-directory', description='列出指定目录的文件', triggers=['列出目录'],
                inputs={'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path']},
                required_tools=['list_files'], instructions=['从当前请求取得 path，再调用 list_files。'],
                success_criteria=['工具成功返回文件列表'], fallback='目录缺失时向用户报告错误。')


async def check_learning():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), tool_root=root)
        sessions = SessionStore(root / 'sessions.db')
        await sessions.initialize()
        files = FileSkills(root)
        store = LearningStore(sessions, files)
        await store.initialize()
        tools = FileTools(root)

        class Models:
            approved = True
            forged = False
            fail = False
            name = 'list-directory'
            before_review = None
            large = False
            async def chat(self, model, messages, **kwargs):
                if self.fail:
                    raise RuntimeError('model offline')
                data = json.loads(messages[1]['content'])
                if 'holdout' in data:
                    assert data['holdout']['id'] not in data['training_ids']
                    if self.before_review:
                        await self.before_review()
                    result = dict(approved=self.approved, matches_holdout=True,
                                  parameterized=True, no_new_permissions=True, reason='参数来自当前请求')
                else:
                    result = {'skill': {**definition(), 'name': self.name}, 'evidence_ids':
                              ['forged'] if self.forged else [x['id'] for x in data['training_experiences']]}
                    if self.large:
                        result['skill']['instructions'] = [f'step {i}: ' + 'x' * 700 for i in range(8)]
                return {'content': json.dumps(result, ensure_ascii=False)}

        models = Models()
        worker = SkillWorker(store, SkillLearner(store, tools, models, settings), settings)
        async def record(index, failed=False):
            sid = (await sessions.create_session())['session_id']
            request = await sessions.begin_request(sid, str(index))
            response = await sessions.complete(sid, request['id'], str(index), f'列出目录 folder-{index}', 'ollama',
                {'content': 'done', 'tool_calls': [{'name': 'list_files', 'arguments': {'path': f'folder-{index}'},
                 'status': 'failed' if failed else 'succeeded', 'result': '{"files":[]}'}]}, skill_job=True)
            return response['skill_job_id'], sid

        for index in range(2):
            identity, _ = await record(index)
            await worker.process_once(identity)
        assert not await files.list()
        identity, _ = await record(99, failed=True)
        await worker.process_once(identity)
        assert not await files.list()
        models.approved = False
        identity, _ = await record(2)
        await worker.process_once(identity)
        assert (await worker.jobs.get(identity))['result']['outcome'] == 'candidate'
        assert not await files.list()
        models.approved = True
        identity, _ = await record(3)
        await worker.process_once(identity)
        assert (await worker.jobs.get(identity))['result']['outcome'] == 'activated'
        loaded = await FileSkills(root).load('list-directory')
        assert 'list_files' in loaded['instructions']
        assert 'folder-' not in loaded['instructions']
        assert (root / loaded['path']).read_text(encoding='utf-8').startswith('---\nname:')
        assert not await worker.process_once(identity)

        target = root / loaded['path']
        target.write_text(target.read_text(encoding='utf-8') + '\nManual change', encoding='utf-8')
        identity, _ = await record(4)
        await worker.process_once(identity)
        state = await worker.jobs.get(identity)
        assert state['status'] == 'succeeded', state
        assert target.read_text(encoding='utf-8').endswith('Manual change')
        target.unlink()
        target.parent.rmdir()
        identity, _ = await record(5)
        await worker.process_once(identity)
        state = await worker.jobs.get(identity)
        assert state['status'] == 'succeeded', state
        assert not await files.list(), 'deleted learned skill was recreated'

        models.forged = True
        identity, _ = await record(6)
        await worker.process_once(identity)
        assert (await worker.jobs.get(identity))['result']['outcome'] == 'invalid_evidence'
        models.forged = False
        identity, sid = await record(7)
        claim = await worker.jobs.claim(30, identity)
        await sessions._call(lambda db: db.execute('UPDATE skill_learning_jobs SET lease_until=0 WHERE id=?', (identity,)))
        assert await store.publish(definition(), source_ids=[identity], job=claim) is None
        await sessions.delete_session(sid)
        assert await worker.jobs.get(identity) is None

        # A file created during the model review remains authoritative.
        models.name = 'manual-directory'
        manual = files.root / models.name / 'SKILL.md'
        async def create_manual():
            manual.parent.mkdir(parents=True, exist_ok=True)
            manual.write_text('manual contents', encoding='utf-8')
        models.before_review = create_manual
        identity, _ = await record(8)
        await worker.process_once(identity)
        assert (await worker.jobs.get(identity))['result']['outcome'] == 'protected'
        assert manual.read_text(encoding='utf-8') == 'manual contents'

        models.name = 'deleted-source'
        identity, sid = await record(9)
        async def delete_source():
            await sessions.delete_session(sid)
        models.before_review = delete_source
        await worker.process_once(identity)
        assert not (files.root / models.name).exists()
        models.before_review = None

        # Model failures retry with a bounded attempt count, without publishing.
        models.fail = True
        identity, _ = await record(10)
        for attempt in range(3):
            await sessions._call(lambda db: db.execute('UPDATE skill_learning_jobs SET available_at=0 WHERE id=?', (identity,)))
            await worker.process_once(identity)
            state = await worker.jobs.get(identity)
            assert state['attempts'] == attempt + 1
            assert state['status'] == ('failed' if attempt == 2 else 'pending'), state
        assert not (files.root / models.name).exists()

        models.fail = False
        models.large = True
        models.name = 'oversized-directory'
        identity, _ = await record(11)
        await worker.process_once(identity)
        assert (await worker.jobs.get(identity))['result']['outcome'] == 'output_budget'
        assert not (files.root / models.name).exists()
        models.large = False
        models.name = 'clipped-directory'
        identity, _ = await record(12)
        small_settings = replace(settings, max_tool_result_bytes=64)
        small_worker = SkillWorker(store, SkillLearner(store, tools, models, small_settings), small_settings)
        await small_worker.process_once(identity)
        assert (await worker.jobs.get(identity))['result']['outcome'] == 'output_budget'
        assert not (files.root / models.name).exists()
        print('skills/learning: ok')


if __name__ == '__main__':
    asyncio.run(check_learning())
