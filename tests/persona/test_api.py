"""HTTP editing, automatic extraction, restart and both chat entry points."""
import asyncio
import json
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path

import httpx

from tests.config.loader import load_test_settings
from x_claw.models.client import ModelRegistry
from x_claw.web.app import create_app
from x_claw.persona.schema import render_document


async def check_persona_api():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), database=root / 'sessions.db', tool_root=root / 'tools',
                           log_file=root / 'app.log', model_io_log_file=root / 'model.log', request_flow_log_file=root / 'flow.log')
        extraction_calls = 0
        async def respond(request):
            nonlocal extraction_calls
            body = json.loads(request.content)
            messages = body['messages']
            if body.get('tools'):
                system = messages[0]['content']
                answer = '小爪认识小林' if '"name":"小爪"' in system and '"preferred_name":"小林"' in system else '默认助手'
                return httpx.Response(200, json={'choices': [{'message': {'content': answer}}]})
            extraction_calls += 1
            try:
                payload = json.loads(messages[1]['content'])
            except ValueError:
                payload = {}
            if 'user_text' in payload:
                text = payload['user_text']
                changes = []
                if '我叫小林' in text:
                    changes.append(dict(document='user', field='preferred_name', operation='set', value='小林', evidence='我叫小林'))
                if '以后你叫小爪' in text:
                    changes.append(dict(document='soul', field='name', operation='set', value='小爪', evidence='以后你叫小爪'))
                payload = {'changes': changes}
            else:
                payload = {'memories': []}
            return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(payload, ensure_ascii=False)}}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as model_client:
            app = create_app(settings, ModelRegistry(settings, model_client))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                    state = await client.get('/api/persona')
                    assert state.status_code == 200, state.text
                    assert (await client.get('/persona')).status_code == 200
                    original = state.json()['user']
                    assert state.json()['soul']['field_sources']['name']['kind'] == 'default'
                    changed = await client.put('/api/persona/user', json={'raw': render_document('user', {'language': 'zh-CN'}), 'expected_revision': original['revision']})
                    assert changed.status_code == 200, changed.text
                    manual = (await client.get('/api/persona')).json()['user']['field_sources']['language']
                    assert manual['kind'] == 'file' and manual['user_text'] is None
                    assert (await client.put('/api/persona/user', json={'raw': original['raw'], 'expected_revision': original['revision']})).status_code == 409
                    sid = (await client.post('/api/sessions')).json()['session_id']
                    message = {'client_message_id': str(uuid.uuid4()), 'content': '我叫小林，以后你叫小爪'}
                    response = await client.post(f'/api/sessions/{sid}/chat', json=message)
                    assert response.status_code == 200, response.text
                    job_id = response.json()['persona_job_id']
                    async with asyncio.timeout(5):
                        while True:
                            job = (await client.get('/api/persona/jobs/' + job_id)).json()
                            if job['status'] in {'succeeded', 'failed'}:
                                break
                            await asyncio.sleep(.01)
                    assert job['status'] == 'succeeded' and job['result']['outcome'] == 'applied', job
                    assert extraction_calls == 1, 'USER/SOUL and long-term memory must share inference'
                    assert (await client.post(f'/api/sessions/{sid}/chat', json=message)).json() == response.json()
                    assert len((await client.get('/api/persona/jobs')).json()) == 1
                    state = (await client.get('/api/persona')).json()
                    assert state['soul']['fields']['name'] == '小爪'
                    source = state['soul']['field_sources']['name']
                    assert source['kind'] == 'conversation' and source['session_id'] == sid
                    assert source['user_text'] == message['content'] and source['source_at'] > 0
            # Files are reloaded after restart; no conversational history is required.
            app = create_app(settings, ModelRegistry(settings, model_client))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                    sid = (await client.post('/api/sessions')).json()['session_id']
                    reply = await client.post(f'/api/sessions/{sid}/chat', json={'client_message_id': str(uuid.uuid4()), 'content': '你叫什么？我叫什么？'})
                    assert reply.json()['content'] == '小爪认识小林', reply.text
                    stateless = await client.post('/api/chat', json={'messages': [{'role': 'user', 'content': '你叫什么？'}]})
                    assert stateless.json()['content'] == '小爪认识小林', stateless.text
                    state = (await client.get('/api/persona')).json()
                    assert state['soul']['field_sources']['name'] == source
                    history = (await client.get('/api/persona/user/history')).json()
                    restored = await client.post('/api/persona/user/restore', json={'history_id': history[-1]['id'], 'expected_revision': state['user']['revision']})
                    assert restored.status_code == 200 and restored.json()['fields'] == {}, restored.text
            disabled = replace(settings, persona_enabled=False)
            app = create_app(disabled, ModelRegistry(disabled, model_client))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                    assert (await client.get('/api/persona')).status_code == 503
                    assert (await client.get('/api/persona/jobs')).status_code == 503
                    sid = (await client.post('/api/sessions')).json()['session_id']
                    response = await client.post(f'/api/sessions/{sid}/chat', json={'client_message_id': str(uuid.uuid4()), 'content': '你叫什么'})
                    assert response.status_code == 200
                    assert 'persona_job_id' not in response.json() and 'persona' not in response.json()
        # A configured profile inside TOOL_ROOT is still inaccessible to generic file tools.
        from x_claw.tools.files import FileTools
        protected = FileTools(root, protected_paths=[settings.persona_root])
        result = json.loads(await protected.execute('read_file', {'path': 'persona/USER.md'}))
        assert 'error' in result
    print('persona/api: ok')


if __name__ == '__main__':
    asyncio.run(check_persona_api())
