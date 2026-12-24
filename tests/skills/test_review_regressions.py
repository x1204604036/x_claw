"""Regression cases discovered by independent review."""
import asyncio
import json
import tempfile
from pathlib import Path

from tests.config.loader import load_test_settings
from tests.skills.fixtures import listing_skill
from x_claw.memory.store import SessionStore
from x_claw.skills.jobs import SkillJobStore
from x_claw.skills.learner import SkillLearner
from x_claw.skills.store import SkillStore
from x_claw.tools.files import FileTools


async def check_skill_review_regressions():
    with tempfile.TemporaryDirectory() as directory:
        sessions = SessionStore(Path(directory) / 'sessions.db')
        await sessions.initialize()
        skills = SkillStore(sessions)
        tools = FileTools(Path(directory) / 'tools')
        session = (await sessions.create_session())['session_id']
        async def record(index, name='list_files'):
            request = await sessions.begin_request(session, str(index))
            await sessions.complete(session, request['id'], str(index), '列出文件', 'ollama', {'content': '结果', 'tool_calls': [{'name': name, 'arguments': {'path': '.'}, 'result': '{"files":[]}', 'status': 'succeeded'}]}, skill_job=True)
            return request['id']
        first, second, third = [await record(index) for index in range(3)]
        for index in range(100):
            await record(index + 3, 'read_file')
        class Models:
            async def chat(self, model, messages, **options):
                data = json.loads(messages[1]['content'])
                if 'holdout' not in data:
                    answer = {'skill': listing_skill(), 'evidence_ids': [row['id'] for row in data['training_experiences']]}
                else:
                    answer = {'approved': True, 'matches_holdout': True, 'parameterized': True, 'no_new_permissions': True, 'reason': '保留案例通过'}
                return {'content': json.dumps(answer, ensure_ascii=False)}
        job = await SkillJobStore(skills).claim(30, third)
        result = await SkillLearner(skills, tools, Models(), load_test_settings({})).learn(job)
        assert result['outcome'] == 'activated', 'newer experiences hid the queued request\'s valid predecessors'
        row = (await skills.list())[0]
        assert set(row['source_ids']) == {first, second, third}
        await skills._call(lambda db: db.execute("UPDATE skill_jobs SET status='succeeded'"))
        await skills._call(lambda db: db.execute('UPDATE skill_experiences SET created_at=0'))
        await SkillJobStore(skills).cleanup(30)
        assert await skills.experiences() == []
        await sessions.delete_session(session)
        row = await skills.get(row['id'])
        assert row['source_ids'] == [], 'expired evidence left source references after explicit session deletion'
        assert 'holdout_id' not in row['validation'], 'validation summary retained a deleted source reference'
        versions = await skills.versions(row['id'])
        assert all(not item['source_ids'] and 'holdout_id' not in item['validation'] for item in versions)
        assert row['status'] == 'active', 'source deletion unexpectedly removed the learned procedure'
    print('skills/review regressions: ok')


if __name__ == '__main__':
    asyncio.run(check_skill_review_regressions())
