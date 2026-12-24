"""Configuration switches must affect recall and durable learning, independently."""
import asyncio
import json
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path

import httpx

from tests.config.loader import load_test_settings
from tests.skills.fixtures import listing_skill
from x_claw.models.client import ModelRegistry
from x_claw.web.app import create_app


async def check_skill_switches():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for enabled in (False, True):
            base = load_test_settings({'SKILLS_ENABLED': str(enabled), 'SKILL_LEARNING_ENABLED': 'false'})
            folder = root / str(enabled)
            settings = replace(base, database=folder / 'sessions.db', tool_root=folder / 'tools', log_file=folder / 'app.log', model_io_log_file=folder / 'model.log', request_flow_log_file=folder / 'flow.log')
            def respond(request):
                body = json.loads(request.content)
                if not body.get('tools'):
                    answer = {'content': '{"memories":[]}'}
                elif body['messages'][-1]['role'] == 'user':
                    answer = {'tool_calls': [{'id': 'list', 'type': 'function', 'function': {'name': 'list_files', 'arguments': '{"path":"."}'}}]}
                else:
                    answer = {'content': '已列出文件'}
                return httpx.Response(200, json={'choices': [{'message': answer}]})
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as model_client:
                app = create_app(settings, ModelRegistry(settings, model_client))
                async with app.router.lifespan_context(app):
                    await app.state.skills.save(listing_skill(), status='active')
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                        sid = (await client.post('/api/sessions')).json()['session_id']
                        response = await client.post(f'/api/sessions/{sid}/chat', json={'client_message_id': str(uuid.uuid4()), 'content': '列出文件'})
                        assert response.status_code == 200, response.text
                        assert bool(response.json()['recalled_skills']) is enabled
                        assert 'skill_job_id' not in response.json()
                        assert (await client.get('/api/skills/experiences')).json() == []
                        assert (await client.get('/api/skills/jobs')).json() == []
    print('skills/switches: ok')


if __name__ == '__main__':
    asyncio.run(check_skill_switches())
