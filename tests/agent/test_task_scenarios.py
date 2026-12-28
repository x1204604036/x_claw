"""General task scenarios, real checkpoint runtime, no external services."""
import asyncio
import copy
import json
import tempfile
from pathlib import Path
from dataclasses import replace
import httpx

from tests.config.loader import load_test_settings
from tests.agent.test_task_runtime import PLAN
from x_claw.agent.react import Agent
from x_claw.agent.controller import TaskController
from x_claw.agent.task_state import blank_state
from x_claw.agent.runtime import RunRuntime
from x_claw.config.settings import TaskConfig
from x_claw.context.builder import ContextBuilder
from x_claw.memory.store import SessionStore
from x_claw.tools.registry import ToolDefinition, ToolRegistry
from x_claw.models.client import ModelRegistry
from x_claw.web.app import create_app


class Scripted:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.inputs = []

    async def chat(self, model, messages, tools):
        self.inputs.append((copy.deepcopy(messages), tools))
        return next(self.replies)


def text(value):
    return {'content': json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else value}


def call(query='agent jobs', name='web_search'):
    return {'tool_calls': [{'id': 'c', 'type': 'function', 'function': {
        'name': name, 'arguments': json.dumps({'query': query} if name == 'web_search' else {'url': query})}}]}


async def check_task_scenarios():
    # Essential gap/evidence identities survive a small task allocation.
    state = blank_state('research')
    state['gaps'] = [dict(id='g', question='What skills?', required=True, status='open', evidence_ids=['e1'])]
    state['evidence'] = [dict(id='e1', source='https://example.com', excerpt='x' * 5000, event_id='x', digest='x')]
    state['candidate'] = 'UNSUPPORTED ANSWER'
    view = TaskController(TaskConfig()).context_view(state)
    assert 'UNSUPPORTED ANSWER' in view
    tools = ToolRegistry()
    executions = []
    async def search(query):
        executions.append(query)
        return {'results': [{'url': 'https://jobs.example/agent', 'content': 'Python、API开发、评测与部署'}]}
    tools.register(ToolDefinition('web_search', 'search', {'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query']}, search, read_only=True))
    # Simple requests do not search. Missing optional weather never blocks food advice.
    food = dict(goal='明天的菜单', deliverables=['具体菜式'], constraints=[], assumptions=['没有额外忌口'],
                gaps=[], mode='direct')
    direct = Scripted([text(food), text('番茄炒蛋、清炒西兰花和米饭。')])
    result = await Agent(direct, tools, 8, 10, task=TaskConfig()).run('test', [{'role': 'user', 'content': '明天吃什么'}])
    assert not executions and '番茄' in result['content'] and result['steps'] == 2
    assert all(not schemas for _, schemas in direct.inputs)
    # Recruiting evidence must map to the plan. Both execution paths share behavior.
    with tempfile.TemporaryDirectory() as directory:
        settings = replace(load_test_settings({}), tool_root=Path(directory), database=Path(directory) / 'state.db')
        model_config = replace(settings.models['ollama'], context_window_tokens=16000)
        compact, _ = ContextBuilder(settings).fit([], [{'role': 'user', 'content': 'research'}], [], model_config,
            task_context=view)
        compact_view = json.JSONDecoder().raw_decode(compact[0]['content'].split('[任务状态]\n', 1)[1])[0]
        assert compact_view['gaps'][0]['id'] == 'g' and compact_view['evidence'][0]['id'] == 'e1'
        for durable in (False, True):
            runtime = None
            if durable:
                store = SessionStore(settings.database)
                await store.initialize()
                sid = (await store.create_session())['session_id']
                rid = (await store.begin_request(sid, 'jobs'))['id']
                await store.start_run(sid, rid, 'ollama', '找工作', None)
                runtime = RunRuntime(store, rid, tools)
            model = Scripted([text(PLAN), call(), text('学习 Python，构建 API，加入评测和部署。'),
                text(dict(decision='finalize', gaps=[dict(id='skills', status='resolved', evidence_ids=['e1'])])),
                text('学习 Python，构建 API，加入评测和部署。')])
            agent = Agent(model, tools, 8, 10, task=TaskConfig())
            result = await agent.run('ollama', [{'role': 'user', 'content': '怎么找到agent开发工作'}],
                context=ContextBuilder(settings), model_config=model_config, runtime=runtime)
            assert result['task_status'] == 'succeeded' and 'Python' in result['content']
            assert result['task']['gaps'][0]['evidence_ids'] == ['e1']
            assert result['steps'] == 5
            assert '学习 Python' in model.inputs[3][0][0]['content']
            assert '[任务状态]' in model.inputs[2][0][0]['content']
            if runtime:
                checkpoint = await runtime.load()
                assert checkpoint['task']['search_calls'] == 1
                # Completed outputs are verified again when resumed.
                checkpoint['acceptance'] = {'files': {'missing.txt': {'exists': True}}}
                await runtime.save(checkpoint)
                again = await agent.run('ollama', [], context=ContextBuilder(settings), model_config=model_config, runtime=runtime)
                assert again['content'] == result['content'] and len(model.inputs) == 5
                assert not again['acceptance']['passed'] and again['task_status'] == 'partial'
        # Resume a checkpoint after execution but before observation: cached tool
        # result must not cause a second request or a second budget charge.
        checkpoint.pop('result')
        checkpoint['task']['phase'] = 'execute'
        checkpoint['task']['gaps'][0]['status'] = 'open'
        checkpoint['task']['review_due'] = True
        checkpoint['step'] = 2
        checkpoint['pending'] = [call()['tool_calls'][0]]
        checkpoint['next_call'] = 0
        checkpoint['conversation'] = checkpoint['conversation'][:-1]
        await runtime.save(checkpoint)
        before = len(executions)
        resumed = Scripted([text('计划'), text(dict(decision='finalize', gaps=[dict(id='skills', status='resolved', evidence_ids=['e1'])])), text('计划完成')])
        await Agent(resumed, tools, 8, 10, task=TaskConfig()).run('ollama', [],
            context=ContextBuilder(settings), model_config=model_config, runtime=runtime)
        assert len(executions) == before
        assert (await runtime.load())['task']['search_calls'] == 1
        # Application wiring uses the configured task controller, not legacy Agent.
        api_model = Scripted([text(food), text('番茄炒蛋配米饭。')])
        async def respond(request):
            payload = json.loads(request.content)
            answer = await api_model.chat('ollama', payload['messages'], payload.get('tools', []))
            return httpx.Response(200, json={'choices': [{'message': {'role': 'assistant', **answer}}]})
        api_settings = replace(settings, task=TaskConfig(), models={**settings.models, 'ollama': model_config},
            database=Path(directory) / 'api.db', default_embedding=None,
            log_file=Path(directory) / 'app.log', model_io_log_file=Path(directory) / 'model.log',
            request_flow_log_file=Path(directory) / 'flow.log')
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
            app = create_app(api_settings, ModelRegistry(api_settings, transport))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
                    response = await client.post('/api/chat', json={'messages': [{'role': 'user', 'content': '明天吃什么'}]})
                    assert response.status_code == 200, response.text
                    assert response.json()['task']['goal'] == food['goal']
                    assert len(api_model.inputs) == 2
    # Irrelevant date/location: reviewer leaves required gap unresolved => partial.
    wrong = Scripted([text(PLAN), call(), text('无法确认'), text(dict(decision='finalize', gaps=[
        dict(id='skills', status='unavailable', evidence_ids=['e1'])])), text('未能确认，提供基础学习建议。')])
    result = await Agent(wrong, tools, 8, 10, task=TaskConfig()).run('test', [{'role': 'user', 'content': '找工作'}])
    assert result['task_status'] == 'partial' and '基础学习建议' in result['content']
    # Malformed plans repair only once, then bounded execution/finalization.
    invalid = Scripted([text('invalid'), text('{}'), text('可直接回答')])
    result = await Agent(invalid, ToolRegistry(), 4, 10, task=TaskConfig()).run('test', [{'role': 'user', 'content': '你好'}])
    assert result['steps'] == 3
    print('task scenarios: ok')


if __name__ == '__main__':
    asyncio.run(check_task_scenarios())
