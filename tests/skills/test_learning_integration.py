"""HTTP completion -> worker -> SKILL.md -> restart -> load_skill."""
import asyncio
import json
import re
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path

import httpx

from tests.config.loader import load_test_settings
from tests.skills.test_learning import definition
from x_claw.models.client import ModelRegistry
from x_claw.web.app import create_app


async def check_learning_integration():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), tool_root=root / 'workspace', database=root / 'sessions.db',
                           default_embedding=None, log_file=root / 'app.log', model_io_log_file=root / 'model.log',
                           request_flow_log_file=root / 'flow.log')
        for index in range(4):
            folder = settings.tool_root / f'folder-{index}'
            folder.mkdir(parents=True)
            (folder / f'result-{index}.txt').write_text('hello', encoding='utf-8')

        def respond(request):
            body = json.loads(request.content)
            messages = body['messages']
            if body.get('tools'):
                last = messages[-1]
                folder = re.search(r'folder-\d', next(m['content'] for m in reversed(messages) if m['role'] == 'user'))[0]
                needs_load = 'list-directory' in messages[0]['content']
                loaded = last['role'] == 'tool' and 'instructions' in json.loads(last['content'])
                if last['role'] == 'user' and needs_load:
                    name, arguments = 'load_skill', {'name': 'list-directory'}
                elif last['role'] == 'user' or loaded:
                    name, arguments = 'list_files', {'path': folder}
                else:
                    return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant', 'content': last['content']}}]})
                answer = {'role': 'assistant', 'tool_calls': [{'id': uuid.uuid4().hex, 'type': 'function',
                          'function': {'name': name, 'arguments': json.dumps(arguments)}}]}
            else:
                try:
                    payload = json.loads(messages[1]['content'])
                except (ValueError, IndexError):
                    payload = {}
                if 'holdout' in payload:
                    result = dict(approved=True, matches_holdout=True, parameterized=True,
                                  no_new_permissions=True, reason='valid')
                elif 'training_experiences' in payload:
                    result = {'skill': definition(), 'evidence_ids': [x['id'] for x in payload['training_experiences']]}
                else:
                    result = {'memories': []}
                answer = {'role': 'assistant', 'content': json.dumps(result, ensure_ascii=False)}
            return httpx.Response(200, json={'choices': [{'message': answer}]})

        async def run_application(restarted):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as model_client:
                app = create_app(settings, ModelRegistry(settings, model_client))
                async with app.router.lifespan_context(app):
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                        session = (await client.post('/api/sessions')).json()['session_id']
                        for index in ([3] if restarted else range(3)):
                            request_body = {'content': f'列出目录 folder-{index}', 'client_message_id': str(uuid.uuid4())}
                            response = await client.post(f'/api/sessions/{session}/chat', json=request_body)
                            assert response.status_code == 200, response.text
                            data = response.json()
                            assert f'result-{index}.txt' in data['content']
                            # Retrying a completed request cannot duplicate evidence or jobs.
                            duplicate = await client.post(f'/api/sessions/{session}/chat', json=request_body)
                            assert duplicate.json() == data
                        if restarted:
                            assert data['recalled_skills'][0]['name'] == 'list-directory'
                            assert data['tool_calls'][0]['name'] == 'load_skill'
                        else:
                            async with asyncio.timeout(10):
                                while True:
                                    job = (await client.get('/api/skills/jobs/' + data['skill_job_id'])).json()
                                    if job['status'] in ('succeeded', 'failed'):
                                        break
                                    await asyncio.sleep(0.02)
                            assert job['result']['outcome'] == 'activated', job
                            assert (settings.tool_root / 'skills/list-directory/SKILL.md').is_file()
                            assert (await client.get('/api/skills')).json()[0]['name'] == 'list-directory'
        await run_application(False)
        await run_application(True)

        disabled = create_app(replace(settings, skill_learning_enabled=False))
        assert disabled.state.sessions.skill_worker is None
        assert disabled.state.sessions.skill_retriever is not None
        assert 'load_skill' in disabled.state.agent.tools.catalog
        await disabled.state.models.aclose()
        # The no-lifespan inspection above opens logging handlers during assembly.
        import logging
        for name in ('x_claw', 'x_claw.request_flow'):
            logger = logging.getLogger(name)
            for handler in logger.handlers[:]:
                logger.removeHandler(handler)
                handler.close()
        print('skills/learning integration: ok')


if __name__ == '__main__':
    asyncio.run(check_learning_integration())
