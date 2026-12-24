"""Interleaved uses of the same tool must not hide a recurring task."""
import asyncio
import json
import tempfile
from pathlib import Path

from tests.config.loader import load_test_settings
from tests.skills.fixtures import listing_skill
from x_claw.memory.store import SessionStore
from x_claw.skills.store import SkillStore
from x_claw.skills.learner import SkillLearner
from x_claw.skills.worker import SkillWorker
from x_claw.tools.files import FileTools


async def check_skill_selection():
    with tempfile.TemporaryDirectory() as directory:
        sessions = SessionStore(Path(directory) / 'sessions.db')
        await sessions.initialize()
        store = SkillStore(sessions)
        tools = FileTools(Path(directory) / 'tools')
        sid = (await sessions.create_session())['session_id']
        ids = []
        for index, task in enumerate(['列出目录中的文件', '列出目录中的文件', '统计备份文件数量', '统计备份文件数量', '列出目录中的文件']):
            req = await sessions.begin_request(sid, str(index))
            ids.append(req['id'])
            await sessions.complete(sid, req['id'], str(index), task, 'ollama', {'content': '结果', 'tool_calls': [{'name': 'list_files', 'arguments': {'path': '.'}, 'result': '{"files":["a.txt"]}', 'status': 'succeeded'}]}, skill_job=True)
        class Models:
            async def chat(self, model, messages, **options):
                payload = json.loads(messages[1]['content'])
                if 'holdout' not in payload:
                    matches = [row['id'] for row in payload['training_experiences'] if row['user_text'] == '列出目录中的文件']
                    answer = {'skill': listing_skill() if len(matches) >= 2 else None, 'evidence_ids': matches}
                else:
                    answer = {'approved': True, 'matches_holdout': True, 'parameterized': True, 'no_new_permissions': True, 'reason': '同一任务目标'}
                return {'content': json.dumps(answer, ensure_ascii=False)}
        worker = SkillWorker(store, SkillLearner(store, tools, Models(), load_test_settings({})), load_test_settings({}))
        await worker.process_once(ids[-1])
        learned = await store.list()
        assert len(learned) == 1, 'unrelated recent tasks hid repeated older tasks'
        assert set(learned[0]['source_ids']) == {ids[0], ids[1], ids[-1]}
    print('skills/selection: ok')


if __name__ == '__main__':
    asyncio.run(check_skill_selection())
