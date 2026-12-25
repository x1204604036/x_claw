"""HTTP approval, restart, cancellation and session isolation integration."""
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
from x_claw.agent.runtime import RunSuspended


async def check_run_controls():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), database=root/'db', tool_root=root/'tools',
            log_file=root/'app.log', model_io_log_file=root/'model.log', request_flow_log_file=root/'flow.log',
            persona_learning_enabled=False, skill_learning_enabled=False,
            tool_policy=[{'tool': 'write_file', 'action': 'approve'}])
        requested = 0
        blocked, entered = asyncio.Event(), asyncio.Event()
        async def respond(request):
            nonlocal requested
            data = json.loads(request.content)
            if not data.get('tools'):
                return httpx.Response(200, json={'choices': [{'message': {'content': '{"memories":[]}'}}]})
            requested += 1
            if any(m.get('content') == 'block' for m in data['messages']):
                entered.set()
                await blocked.wait()
            if data['messages'][-1]['role'] == 'tool':
                message = {'role': 'assistant', 'content': 'done'}
            else:
                message = {'role': 'assistant', 'tool_calls': [{'id': 'w1', 'type': 'function', 'function': {
                    'name': 'write_file', 'arguments': '{"path":"a.txt","content":"saved"}'}}]}
            return httpx.Response(200, json={'choices': [{'message': message}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as model_client:
            app = create_app(settings, ModelRegistry(settings, model_client))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                    sid = (await client.post('/api/sessions')).json()['session_id']
                    assert (await client.post('/api/chat', json={'messages': [{'role': 'user', 'content': 'save'}]})).status_code == 409
                    other = (await client.post('/api/sessions')).json()['session_id']
                    body = {'client_message_id': str(uuid.uuid4()), 'content': 'save'}
                    response = await client.post(f'/api/sessions/{sid}/chat', json=body)
                    assert response.status_code == 202, response.text
                    rid = response.json()['run_id']
                    url = f'/api/sessions/{sid}/runs/{rid}'
                    run = (await client.get(url)).json()
                    assert run['status'] == 'waiting_approval' and run['resumable']
                    assert not (root/'tools/a.txt').exists()
                    assert (await client.post(f'/api/sessions/{sid}/chat', json={
                        'client_message_id': str(uuid.uuid4()), 'content': 'another'})).status_code == 409
                    assert (await client.post(f'/api/sessions/{other}/runs/{rid}/approve', json={'execution_id': '1:0'})).status_code == 404
                    assert (await client.post(url+'/approve', json={'execution_id': 'bad'})).status_code == 409
                    assert (await client.post(url+'/approve', json={'execution_id': '1:0'})).status_code == 200
            # Exact pending tool and approval survive a fresh application instance.
            app = create_app(settings, ModelRegistry(settings, model_client))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                    response = await client.post(url+'/resume')
                    assert response.status_code == 200, response.text
                    assert response.json()['content'] == 'done' and requested == 2
                    assert (root/'tools/a.txt').read_text() == 'saved'
                    assert (await client.post(url+'/resume')).status_code == 409
                    assert (await client.post(f'/api/sessions/{sid}/chat', json=body)).json() == response.json()
                    new_sid = (await client.post('/api/sessions')).json()['session_id']
                    task = asyncio.create_task(client.post(f'/api/sessions/{new_sid}/chat', json={
                        'client_message_id': str(uuid.uuid4()), 'content': 'block'}))
                    await asyncio.wait_for(entered.wait(), 5)
                    runs = (await client.get(f'/api/sessions/{new_sid}/runs')).json()['runs']
                    cancel_url = f"/api/sessions/{new_sid}/runs/{runs[0]['id']}"
                    assert (await client.post(cancel_url+'/resume')).status_code == 409
                    assert (await client.post(cancel_url+'/cancel')).status_code == 200
                    cancelled = await asyncio.wait_for(task, 5)
                    assert cancelled.status_code == 202 and cancelled.json()['status'] == 'cancelled'
                    assert (await client.get(cancel_url)).json()['status'] == 'cancelled'
                    # Cancel while resume is still claiming its durable state.
                    sid = (await client.post('/api/sessions')).json()['session_id']
                    pending = (await client.post(f'/api/sessions/{sid}/chat', json={
                        'client_message_id': str(uuid.uuid4()), 'content': 'save'})).json()['run_id']
                    service = app.state.sessions
                    original_call = service.store._call
                    claiming = asyncio.Event()
                    stalled = False
                    async def delayed(operation):
                        nonlocal stalled
                        if not stalled and service._active.get(pending) is asyncio.current_task():
                            stalled = True
                            claiming.set()
                            await asyncio.Event().wait()
                        return await original_call(operation)
                    service.store._call = delayed
                    resume = asyncio.create_task(service.resume_run(sid, pending))
                    await asyncio.wait_for(claiming.wait(), 5)
                    await service.cancel_run(sid, pending)
                    try:
                        await asyncio.wait_for(resume, 5)
                    except RunSuspended as exc:
                        assert exc.status == 'cancelled'
                    else:
                        raise AssertionError('cancel during resume did not suspend')
                    service.store._call = original_call
                    assert pending not in service._active
                    assert (await service.store.get_run(sid, pending))['status'] == 'cancelled'
            timeout_app = create_app(replace(settings, request_timeout_seconds=0.1), ModelRegistry(settings, model_client))
            async with timeout_app.router.lifespan_context(timeout_app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=timeout_app), base_url='http://test') as client:
                    sid = (await client.post('/api/sessions')).json()['session_id']
                    response = await client.post(f'/api/sessions/{sid}/chat', json={
                        'client_message_id': str(uuid.uuid4()), 'content': 'block'})
                    assert response.status_code == 504, response.text
        print('run control API checks: ok')


if __name__ == '__main__':
    asyncio.run(check_run_controls())
