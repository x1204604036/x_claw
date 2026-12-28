"""Real search schemas and persona must fit before and after a tool result."""
import asyncio
import json
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx

from tests.config.loader import load_test_settings
from x_claw.config.settings import TaskConfig, SearchConfig
from x_claw.context.builder import ContextBuilder
from x_claw.models.client import ModelRegistry
from x_claw.tools.search import TavilyTools
from x_claw.web.app import create_app


async def _check_task_search_budget(verbose=False):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), task=TaskConfig(),
            search=SearchConfig(enabled=True, api_key='test'),
            database=root / 'state.db', tool_root=root / 'tools',
            log_file=root / 'app.log', model_io_log_file=root / 'model.log',
            request_flow_log_file=root / 'flow.log', default_embedding=None,
            memory_learning_enabled=False, persona_learning_enabled=False, skill_learning_enabled=False)
        config = replace(settings.models['ollama'], context_window_tokens=8192, max_output_tokens=1024, tokenizer_path=None)
        settings = replace(settings, models={**settings.models, 'ollama': config})
        builder = ContextBuilder(settings)
        budget = builder.input_budget(config)
        assert budget == 5529
        seen, searches = [], []
        plan = dict(goal='查询北京明天的天气', deliverables=['给出有来源的具体预报'], constraints=['不可编造数据'],
            assumptions=[], gaps=[dict(id='weather', question='北京明天的实际天气预报是什么？', required=True)], mode='execute')
        if verbose:
            plan['deliverables'] = [('提供有来源的天气情况并区分预报与实测。' * 10) for _ in range(5)]
            plan['constraints'] = [('不要编造数据，核对日期地点，缺失时如实说明。' * 10) for _ in range(5)]
            plan['assumptions'] = ['用户希望了解北京明天的一般天气情况。' * 10] * 3

        async def respond(request):
            payload = json.loads(request.content)
            seen.append(payload)
            assert builder.estimate(payload['messages'], payload.get('tools', []), config) <= budget
            system = payload['messages'][0]['content']
            if system.startswith('[任务规划]'):
                answer = {'content': json.dumps(plan, ensure_ascii=False)}
            elif system.startswith('[任务复核]'):
                answer = {'content': json.dumps(dict(decision='finalize', gaps=[dict(id='weather', status='resolved', evidence_ids=['e1'])]))}
            elif payload.get('tools') and not any(m['role'] == 'tool' for m in payload['messages']):
                answer = {'tool_calls': [dict(id='weather', type='function', function=dict(name='web_search', arguments='{"query":"Beijing tomorrow weather"}'))]}
            else:
                answer = {'content': '北京明天晴，-3 至 5℃。来源：[预报](https://weather.example/beijing)。'}
            return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant', **answer}}]})

        async def fake_search(service, query, topic='general', time_range=None):
            searches.append(query)
            return {'results': [dict(url='https://weather.example/beijing', title='北京明天天气',
                content='北京明天晴，-3 至 5℃。' * 300)]}

        with patch.object(TavilyTools, 'web_search', fake_search):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
                app = create_app(settings, ModelRegistry(settings, transport))
                async with app.router.lifespan_context(app):
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
                        sid = (await client.post('/api/sessions')).json()['session_id']
                        response = await client.post(f'/api/sessions/{sid}/chat', json={
                            'client_message_id': str(uuid.uuid4()), 'content': '明天北京天气'})
                        assert response.status_code == 200, (response.text, len(seen), (root / 'app.log').read_text(encoding='utf-8')[-2000:])
                        assert searches == ['Beijing tomorrow weather'], (response.json()['task']['stop_reason'], len(seen))
                        assert '-3' in response.json()['content']
                        assert response.json()['task_status'] == 'succeeded'
                        assert 4 <= len(seen) <= 5
                        # Only the model-facing summary may shrink; the exact
                        # generated plan remains in the durable checkpoint.
                        assert response.json()['task']['constraints'] == plan['constraints']
                        assert response.json()['task']['deliverables'] == plan['deliverables']
                        assert all(p['max_tokens'] == 1024 for p in seen)


async def check_task_search_budget():
    await _check_task_search_budget()
    await _check_task_search_budget(verbose=True)
    print('task search budget: ok')


if __name__ == '__main__':
    asyncio.run(check_task_search_budget())
