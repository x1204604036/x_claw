"""File skill discovery, activation, execution and removal of SQL persistence."""
import asyncio
import json
import logging
import sqlite3
import tempfile
from dataclasses import replace
from contextlib import closing
from pathlib import Path

import httpx

from tests.config.loader import load_test_settings
from x_claw.agent.react import Agent
from x_claw.context.builder import ContextBuilder
from x_claw.memory.store import SessionStore
from x_claw.skills.filesystem import FileSkills, register_clock
from x_claw.tools.files import FileTools
from x_claw.web.app import create_app


async def check_file_skills():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        target = root / 'skills' / 'write-current-time' / 'SKILL.md'
        target.parent.mkdir(parents=True)
        target.write_text(Path(__file__).with_name('fixtures').joinpath('write-current-time', 'SKILL.md').read_text(encoding='utf-8'), encoding='utf-8')
        (target.parent / 'reference.md').write_text('resource contents', encoding='utf-8')
        skills = FileSkills(root)
        items = await skills.list()
        assert len(items) == 1 and 'instructions' not in items[0]
        loaded = await skills.load('write-current-time')
        assert 'current_time' in loaded['instructions']
        assert (await skills.read_resource('write-current-time', 'reference.md'))['content'] == 'resource contents'
        for name, path in [('..', 'SKILL.md'), ('write-current-time', '../../outside.txt')]:
            try:
                await skills.read_resource(name, path)
            except ValueError:
                pass
            else:
                raise AssertionError('out of scope path accepted')
        old_version = items[0]['version']
        target.write_text(target.read_text(encoding='utf-8') + '\nUpdated instructions.\n', encoding='utf-8')
        assert (await skills.list())[0]['version'] != old_version
        bad = root / 'skills' / 'invalid' / 'SKILL.md'
        bad.parent.mkdir()
        bad.write_text('no frontmatter', encoding='utf-8')
        assert len(await skills.list()) == 1

        settings = load_test_settings({})
        tools = FileTools(root)
        register_clock(tools)
        skills.register_tools(tools)
        builder = ContextBuilder(settings)
        messages, _ = builder.fit([], [{'role': 'user', 'content': 'save time'}], tools.schemas,
                                  settings.models['ollama'], skills=items)
        assert 'load_skill' in messages[0]['content']
        assert loaded['instructions'] not in messages[0]['content']

        class Models:
            step = 0

            async def chat(self, model, messages, schemas):
                self.step += 1
                if self.step == 1:
                    name, args = 'load_skill', {'name': 'write-current-time'}
                elif self.step == 2:
                    assert 'instructions' in json.loads(messages[-1]['content'])
                    name, args = 'current_time', {}
                elif self.step == 3:
                    stamp = json.loads(messages[-1]['content'])['time']
                    name, args = 'write_file', {'path': 'time.txt', 'content': stamp + '\n'}
                else:
                    return {'content': 'saved'}
                return {'tool_calls': [{'id': str(self.step), 'type': 'function',
                                       'function': {'name': name, 'arguments': json.dumps(args)}}]}

        result = await Agent(Models(), tools, 4, 10).run('ollama', [{'role': 'user', 'content': 'save time'}],
                    context=builder, model_config=settings.models['ollama'], skills=await skills.list())
        assert result['recalled_skills'][0]['name'] == 'write-current-time'
        assert (root / 'time.txt').read_text().strip() == json.loads(result['tool_calls'][1]['result'])['time']
        store = SessionStore(root / 'sessions.db')
        await store.initialize()
        with closing(sqlite3.connect(store.path)) as db:
            assert not db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('skills','skill_versions','skill_embeddings')").fetchall()
        isolated = replace(settings, tool_root=root, database=store.path,
                           log_file=root/'app.log', model_io_log_file=root/'model.log', request_flow_log_file=root/'flow.log')
        app = create_app(isolated)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            assert (await client.get('/api/skills')).status_code == 200
            assert (await client.get('/api/skills/write-current-time')).json()['instructions']
            assert (await client.post('/api/skills', json={})).status_code == 405
        await app.state.models.aclose()
        for name in ('x_claw', 'x_claw.request_flow'):
            owner = logging.getLogger(name)
            for handler in owner.handlers[:]:
                owner.removeHandler(handler)
                handler.close()
        print('skills/filesystem: ok')


if __name__ == '__main__':
    asyncio.run(check_file_skills())
