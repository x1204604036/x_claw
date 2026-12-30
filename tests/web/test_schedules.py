"""Schedule persistence, execution, HTTP validation and recovery checks."""
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import time
from unittest.mock import AsyncMock

import httpx

from tests.config.loader import load_test_settings
from x_claw.memory.store import SessionStore
from x_claw.scheduling import ScheduleStore, ScheduleWorker, next_time
from x_claw.operations import Admission
from x_claw.web.app import create_app
from x_claw.models.client import ModelRegistry


def definition(**values):
    return dict(name='Daily report', skill='report', model='ollama', inputs={'topic':'test'},
                kind='interval', interval_seconds=60, timezone='Asia/Shanghai', **values)


async def check_schedules():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        store = SessionStore(root/'db')
        await store.initialize()
        jobs = ScheduleStore(store)
        await jobs.initialize()
        original = definition(enabled=True)
        plan = await jobs.save(original)
        assert original['enabled'], 'save must not mutate caller input'
        due = plan['next_run_at']
        assert not await jobs.dispatch(due-1)
        due = time.time()-10000
        await store._call(lambda db: db.execute('UPDATE schedules SET next_run_at=?', (due,)))
        dispatch_now = time.time()
        counts = await asyncio.gather(jobs.dispatch(dispatch_now), jobs.dispatch(dispatch_now))
        assert sum(counts) == 1
        assert (await jobs.plans())[0]['next_run_at'] == dispatch_now+60
        assert (await jobs.history())['total'] == 1
        try:
            await jobs.trigger(plan['id'])
        except ValueError:
            pass
        else:
            raise AssertionError('overlapping task accepted')
        await jobs.toggle(plan['id'], False)
        assert (await jobs.history())['runs'][0]['status'] == 'cancelled'
        await jobs.trigger(plan['id'])  # manual execution of a paused plan is allowed
        claimed = await jobs.claim()
        assert claimed['status'] == 'running' and claimed['session_id']
        assert await jobs.claim() is None
        await jobs.recover()
        assert (await jobs.history())['runs'][0]['status'] == 'interrupted'
        assert await jobs.claim() is None, 'running work must not be replayed'
        await jobs.trigger(plan['id'])
        updated = definition(enabled=True)
        updated['inputs'] = {'topic':'new'}
        await jobs.save(updated, plan['id'])
        assert (await jobs.history())['runs'][0]['status'] == 'cancelled'
        await jobs.trigger(plan['id'])
        restarted = ScheduleStore(SessionStore(root/'db'))
        await restarted.initialize()
        await restarted.recover()
        assert (await restarted.claim())['definition']['inputs']['topic'] == 'new'
        await jobs.delete(plan['id'])
        assert not await jobs.plans() and (await jobs.history())['total'] == 4
        # Independent history is retained even when session cleanup removes its trace.
        history = await jobs.history()
        for run in history['runs']:
            if run['session_id']:
                await store.delete_session(run['session_id'])
        assert (await jobs.history())['total'] == 4

        # Daily wall clock follows DST, skipping nonexistent times and duplicate folds.
        daily = {'kind':'daily','timezone':'America/New_York','daily_time':'02:30'}
        before = datetime(2026,3,8,5,tzinfo=timezone.utc).timestamp()
        assert datetime.fromtimestamp(next_time(daily,before),timezone.utc).isoformat() == '2026-03-09T06:30:00+00:00'
        daily['daily_time'] = '01:30'
        first_fold = datetime(2026,11,1,5,30,tzinfo=timezone.utc).timestamp()
        assert next_time(daily,first_fold) == datetime(2026,11,2,6,30,tzinfo=timezone.utc).timestamp()

        # Worker snapshots, admission and failure handling without an HTTP server.
        plan = await jobs.save(definition(enabled=False))
        await jobs.trigger(plan['id'])
        sessions = AsyncMock()
        sessions.chat.return_value = {'content':'report ready'}
        skills = AsyncMock()
        skills.load.return_value = {'instructions':'Write a report'}
        settings = load_test_settings({})
        admission = Admission(1)
        worker = ScheduleWorker(jobs,sessions,skills,settings,admission)
        assert admission.enter()
        assert not await worker.process_once()
        admission.leave()
        assert await worker.process_once()
        assert 'Write a report' in sessions.chat.call_args.args[3]
        assert (await jobs.history())['runs'][0]['result']['content'] == 'report ready'
        assert admission.active == 0
        sessions.chat.side_effect = RuntimeError('fail')
        await jobs.trigger(plan['id'])
        await worker.process_once()
        assert (await jobs.history())['runs'][0]['status'] == 'failed'
        sessions.chat.side_effect = asyncio.CancelledError()
        await jobs.trigger(plan['id'])
        try:
            await worker.process_once()
        except asyncio.CancelledError:
            pass
        assert (await jobs.history())['runs'][0]['status'] == 'interrupted' and admission.active == 0

        once = await jobs.save({**definition(), 'kind':'once', 'run_at':time.time()+60})
        assert await jobs.dispatch(once['next_run_at']) == 1
        assert not next(p for p in await jobs.plans() if p['id'] == once['id'])['enabled']
        assert await jobs.dispatch(once['next_run_at']+1000) == 0
        run = await jobs.claim()
        request = await store.begin_request(run['session_id'], run['id'])
        await store._call(lambda db: db.execute("UPDATE chat_requests SET status='waiting_approval' WHERE id=?", (request['id'],)))
        await jobs.finish(run['id'],'needs_attention')
        try:
            await jobs.trigger(once['id'])
        except ValueError:
            pass
        else:
            raise AssertionError('plan awaiting approval must not overlap')
        response = await store.complete(run['session_id'], request['id'], run['id'], 'scheduled instructions',
                                       'ollama', {'content':'resumed'}, memory_job=True, persona_job=True, skill_job=True)
        assert not response.get('memory_job_id') and not response.get('persona_job_id')
        resumed = next(r for r in (await jobs.history())['runs'] if r['id'] == run['id'])
        assert resumed['status'] == 'succeeded' and resumed['result']['content'] == 'resumed'

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), database=root/'db', tool_root=root/'workspace',
            persona_dir=root/'persona', log_file=root/'app.log', model_io_log_file=root/'model.log',
            request_flow_log_file=root/'flow.log', default_embedding=None,
            persona_learning_enabled=False, skill_learning_enabled=False)
        skill_dir = settings.tool_root/'skills'/'report'
        skill_dir.mkdir(parents=True)
        (skill_dir/'SKILL.md').write_text('---\nname: report\ndescription: Write report\n---\nWrite the requested report.',encoding='utf-8')
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200,json={
            'choices':[{'message':{'role':'assistant','content':'scheduled report'}}]}))) as model_client:
            app = create_app(settings,ModelRegistry(settings,model_client))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    assert (await client.get('/schedules')).status_code == 200
                    assert (await client.get('/static/schedules.js')).status_code == 200
                    body = definition(enabled=False)
                    for bad in ({'timezone':'Invalid/Zone'}, {'interval_seconds':0}, {'skill':'missing'},
                                {'model':'missing'}, {'kind':'daily','daily_time':'25:00'},
                                {'kind':'once','run_at':time.time()-10,'enabled':True}, {'extra':'bad'}):
                        response = await client.post('/api/schedules',json={**body,**bad})
                        assert response.status_code == 422, response.text
                    response = await client.post('/api/schedules',json=body)
                    assert response.status_code == 200, response.text
                    plan_id = response.json()['id']
                    assert (await client.get('/api/schedules')).json()[0]['id'] == plan_id
                    assert (await client.post(f'/api/schedules/{plan_id}/trigger')).status_code == 200
                    async with asyncio.timeout(10):
                        while True:
                            history = (await client.get('/api/schedules/runs')).json()
                            if history['runs'] and history['runs'][0]['status'] not in {'pending','running'}:
                                break
                            await asyncio.sleep(.02)
                    run = history['runs'][0]
                    assert run['status'] == 'succeeded', run
                    assert run['result']['content'] == 'scheduled report'
                    assert not run['result'].get('memory_job_id')
                    assert not await app.state.sessions.memory_worker.jobs.recent()
                    assert (await client.get(f"/api/sessions/{run['session_id']}/runs")).json()['runs']
                    assert (await client.put(f'/api/schedules/{plan_id}',json={**body,'name':'Edited'})).status_code == 200
                    assert (await client.patch(f'/api/schedules/{plan_id}',json={'enabled':True})).json()['enabled']
                    assert not (await client.patch(f'/api/schedules/{plan_id}',json={'enabled':False})).json()['enabled']
                    assert (await client.get('/api/schedules/runs?limit=0')).status_code == 422
                    assert (await client.delete(f'/api/schedules/{plan_id}')).status_code == 200
                    assert (await client.delete(f'/api/schedules/{plan_id}')).status_code == 404
                    assert (await client.get('/api/schedules/runs')).json()['total'] == 1
    print('schedules: ok')


if __name__ == '__main__':
    asyncio.run(check_schedules())
