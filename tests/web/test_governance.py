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


async def check_governance():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), database=root/'state/db', tool_root=root/'state/workspace',
            log_file=root/'app.log', model_io_log_file=root/'model.log', request_flow_log_file=root/'flow.log',
            default_embedding=None, persona_learning_enabled=False, skill_learning_enabled=False, max_concurrent_requests=1)
        entered = asyncio.Event()
        async def respond(request):
            body = json.loads(request.content)
            if body.get('tools') and body['messages'][-1].get('content') == 'block':
                entered.set()
                await asyncio.Event().wait()
            return httpx.Response(200, json={'choices':[{'message':{'role':'assistant','content':'done'},'finish_reason':'stop'}],
                'usage':{'prompt_tokens':5,'completion_tokens':1}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as model_client:
            app = create_app(settings, ModelRegistry(settings, model_client))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    assert (await client.get('/health/ready')).status_code == 200
                    sid = (await client.post('/api/sessions')).json()['session_id']
                    body = {'client_message_id':str(uuid.uuid4()),'content':'pretend',
                        'acceptance':{'files':{'missing.txt':{'exists':True}}}}
                    response = await client.post(f'/api/sessions/{sid}/chat',json=body)
                    assert response.status_code == 200, response.text
                    data = response.json()
                    assert data['task_status'] == 'partial' and not data['acceptance']['passed']
                    assert 'memory_job_id' not in data
                    detail = (await client.get(f"/api/sessions/{sid}/runs/{data['run_id']}")).json()
                    assert detail['status'] == 'acceptance_failed' and not detail['resumable']
                    assert detail['usage']['charged_tokens'] == 6
                    assert (await client.post(f'/api/sessions/{sid}/chat',json=body)).json() == data
                    body = {'client_message_id':str(uuid.uuid4()),'content':'block'}
                    task = asyncio.create_task(client.post(f'/api/sessions/{sid}/chat',json=body))
                    await asyncio.wait_for(entered.wait(),5)
                    assert (await client.get('/health/live')).status_code == 200
                    busy = await client.post(f'/api/sessions/{sid}/chat',json=body)
                    assert busy.status_code == 503 and busy.headers['retry-after'] == '1'
                    rid = (await client.get(f'/api/sessions/{sid}/runs')).json()['runs'][0]['id']
                    assert (await client.post(f'/api/sessions/{sid}/runs/{rid}/cancel')).status_code == 200
                    assert (await asyncio.wait_for(task,5)).status_code == 202
                    usage = (await client.get('/api/usage')).json()
                    assert usage['model_calls'] == 2 and usage['includes_reservations']
                    # Crash after the final checkpoint must not preserve stale artifact acceptance.
                    (settings.tool_root/'artifact.txt').write_text('ok',encoding='utf-8')
                    complete = app.state.sessions.store.complete
                    async def interrupted(*args, **kwargs):
                        raise OSError('simulated commit failure')
                    app.state.sessions.store.complete = interrupted
                    response = await client.post(f'/api/sessions/{sid}/chat',json={
                        'client_message_id':str(uuid.uuid4()),'content':'done',
                        'acceptance':{'files':{'artifact.txt':{'equals':'ok'}}}})
                    assert response.status_code == 502
                    app.state.sessions.store.complete = complete
                    rid = (await client.get(f'/api/sessions/{sid}/runs')).json()['runs'][0]['id']
                    (settings.tool_root/'artifact.txt').unlink()
                    response = await client.post(f'/api/sessions/{sid}/runs/{rid}/resume')
                    assert response.status_code == 200, response.text
                    assert not response.json()['acceptance']['passed']
        print('governance API checks: ok')


if __name__ == '__main__':
    asyncio.run(check_governance())
