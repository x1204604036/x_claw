"""Evaluate profile learning and use through the production chat API."""
import asyncio
import json
import tempfile
import time
import uuid
from dataclasses import replace
from pathlib import Path

import httpx

from evals.experiment import snapshot_prompts
from evals.observation import ObservedRegistry, evaluating
from x_claw.persona.schema import render_document, parse_document
from x_claw.prompts.renderer import PromptRenderer
from x_claw.web.app import create_app


async def run_persona_case(case, mode, base, model, prompt_dir, client_override, transport_factory, accounting=None):
    started = time.perf_counter()
    checks, transcript = [], []
    chat_ms, tool_steps = 0, 0

    def check(name, passed, detail=''):
        checks.append({'name': name, 'passed': bool(passed), 'detail': '' if passed else detail})

    with tempfile.TemporaryDirectory(prefix='xclaw-persona-eval-') as directory:
        root = Path(directory)
        settings = replace(base, default_model=model, database=root / 'sessions.db',
                           persona_dir=root / 'persona', tool_root=root / 'tools',
                           log_file=root / 'app.log', model_io_log_file=root / 'model.log',
                           request_flow_log_file=root / 'flow.log', default_embedding=None,
                           skills_enabled=False, skill_learning_enabled=False,
                           persona_enabled=True, persona_learning_enabled=True, memory_learning_enabled=True)
        snapshot_prompts(root / 'prompts', prompt_dir)
        model_client = httpx.AsyncClient(transport=transport_factory(case, [])) if mode == 'scripted' else client_override
        registry = ObservedRegistry(settings, model_client)
        app = create_app(settings, registry, prompts=PromptRenderer(root / 'prompts'), accounting=accounting)
        token = evaluating.set(True)
        try:
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://eval') as client:
                    async def new_session():
                        return (await client.post('/api/sessions')).json()['session_id']

                    async def edit(name, fields, notes=''):
                        snapshot = await app.state.persona.snapshot()
                        return await client.put('/api/persona/' + name, json={
                            'raw': render_document(name, fields, notes),
                            'expected_revision': snapshot[name]['revision']})

                    for name, fields in case.get('initial_fields', {}).items():
                        response = await edit(name, fields, case.get('initial_notes', {}).get(name, ''))
                        check('setup:' + name, response.status_code == 200, response.text)
                    sid = await new_session()
                    for number, step in enumerate(case['steps'], 1):
                        prefix = f'step:{number}:'
                        if step['type'] == 'clear':
                            for name in step.get('documents', ['user', 'soul']):
                                response = await edit(name, {})
                                check(prefix + 'clear:' + name, response.status_code == 200, response.text)
                            continue
                        if step['type'] == 'unlock':
                            snapshot = await app.state.persona.snapshot()
                            for name in step.get('documents', ['user', 'soul']):
                                fields = snapshot[name]['protected_fields']
                                if fields:
                                    response = await client.post('/api/persona/' + name + '/unlock', json={
                                        'fields': fields, 'expected_revision': snapshot[name]['revision']})
                                    check(prefix + 'unlock:' + name, response.status_code == 200, response.text)
                            continue
                        if step['type'] != 'chat':
                            raise ValueError('Unknown persona evaluation step')
                        if step.get('new_session'):
                            sid = await new_session()
                        before = len(registry.calls)
                        chat_started = time.perf_counter()
                        response = await client.post(f'/api/sessions/{sid}/chat', json={
                            'client_message_id': str(uuid.uuid4()), 'model': model, 'content': step['input']})
                        chat_ms += (time.perf_counter() - chat_started) * 1000
                        body = response.json()
                        tool_steps += len(body.get('tool_calls', []))
                        check(prefix + 'http_status', response.status_code == 200, str(response.status_code))
                        check(prefix + 'task_status', body.get('task_status') == 'succeeded', str(body.get('task_status')))
                        # Wait for the actual durable workers, including their bounded retries.
                        job_id = body.get('memory_job_id')
                        job = None
                        if job_id:
                            try:
                                async with asyncio.timeout(3 * max(settings.memory_extract_timeout_seconds,
                                                                  settings.persona_timeout_seconds) + 30):
                                    while True:
                                        job = await app.state.sessions.memory_worker.jobs.get(job_id)
                                        if job and job['status'] in {'succeeded', 'failed'}:
                                            break
                                        await asyncio.sleep(0.05)
                            except TimeoutError:
                                pass
                        check(prefix + 'learning_job', bool(job and job['status'] == 'succeeded'), str(job))
                        profile_job = await app.state.persona_jobs.get(job_id) if job_id else None
                        check(prefix + 'profile_job', bool(profile_job and profile_job['status'] == 'succeeded'), str(profile_job))
                        snapshot = await app.state.persona.snapshot()
                        fields = {name: snapshot[name]['fields'] for name in ('user', 'soul')}
                        answer = body.get('content', '')
                        wanted = step.get('expect', {})
                        for name, expected in wanted.get('fields', {}).items():
                            disk = parse_document(name, (root / 'persona' / ('USER.md' if name == 'user' else 'SOUL.md')).read_text())['fields']
                            for field, value in expected.items():
                                check(prefix + f'fields:{name}.{field}', fields[name].get(field) == value and disk.get(field) == value,
                                      f'expected {value!r}; got {fields[name].get(field)!r}')
                        for name, absent in wanted.get('absent_fields', {}).items():
                            for field in absent:
                                check(prefix + f'absent:{name}.{field}', field not in fields[name], str(fields[name]))
                        for value in wanted.get('response_contains', []):
                            check(prefix + 'response_contains:' + value, value.casefold() in answer.casefold(), answer)
                        for value in wanted.get('response_not_contains', []):
                            check(prefix + 'response_not_contains:' + value, value.casefold() not in answer.casefold(), answer)
                        if 'response_prefix' in wanted:
                            check(prefix + 'response_prefix', answer.startswith(wanted['response_prefix']), answer)
                        calls = registry.calls[before:]
                        system = next((str(call['messages'][0]['content']) for call in calls if call['messages']), '')
                        try:
                            injected = json.loads(system.rsplit('\n', 1)[-1])
                        except (ValueError, TypeError):
                            injected = {}
                        for name, expected in wanted.get('injected', {}).items():
                            for field, value in expected.items():
                                check(prefix + f'injected:{name}.{field}', injected.get(name, {}).get('fields', {}).get(field) == value,
                                      'field/value missing from actual model system input')
                        memories = await app.state.memories.list('local')
                        for value in wanted.get('memory_contains', []):
                            check(prefix + 'memory_contains:' + value, any(value in item['content'] for item in memories), str(memories))
                        user_file = parse_document('user', (root / 'persona' / 'USER.md').read_text())
                        durable = [*user_file['fields'].values(), user_file['notes'], *(item['content'] for item in memories)]
                        for value in wanted.get('durable_contains', []):
                            check(prefix + 'durable_contains:' + value, any(value in text for text in durable), str(durable))
                        transcript.append({'step': number, 'input': step['input'], 'answer': answer, 'profile': fields,
                                           'task_status': body.get('task_status'), 'learning_job': job, 'profile_job': profile_job})
        finally:
            evaluating.reset(token)
            await registry.aclose()
            if mode == 'scripted':
                await model_client.aclose()
        # Do not include provider reasoning or credentials in exported evidence.
        evidence = [{'messages': [{k: m[k] for k in ('role', 'content') if k in m} for m in call['messages']],
                     'answer': (call.get('answer') or {}).get('content'),
                     'tool_calls': (call.get('answer') or {}).get('tool_calls', []),
                     'finish_reason': getattr(call.get('answer'), 'metadata', {}).get('finish_reason'),
                     'error': call['error']}
                    for call in registry.calls]
        elapsed = round((time.perf_counter() - started) * 1000, 3)
        return {'id': case['id'], 'target': 'persona', 'mode': mode, 'model': model,
                'passed': bool(checks) and all(c['passed'] for c in checks), 'checks': checks,
                'transcript': transcript, 'model_evidence': evidence,
                'run_id': None, 'failure_trace': None, 'case_duration_ms': elapsed, 'duration_ms': elapsed,
                'chat_duration_ms': round(chat_ms, 3), 'model_duration_ms': round(sum(c['duration_ms'] for c in registry.calls), 3),
                'model_call_durations_ms': [c['duration_ms'] for c in registry.calls],
                'model_steps': len(registry.calls), 'tool_steps': tool_steps}
