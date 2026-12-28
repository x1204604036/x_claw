"""An uncooperative model cannot bypass the server-side finalization guard."""
import asyncio
import json
from x_claw.agent.react import Agent
from x_claw.config.settings import TaskConfig
from x_claw.tools.registry import ToolRegistry, ToolDefinition
from x_claw.context.builder import ContextBuilder, ContextTooLong
from tests.config.loader import load_test_settings


PLAN = dict(goal='找工作', deliverables=['基于岗位要求制定学习计划'], constraints=[], assumptions=[],
            gaps=[dict(id='skills', question='岗位要求什么技能', required=True)], mode='execute')


async def check_task_runtime():
    executed = []
    tools = ToolRegistry()
    async def search(query):
        executed.append(query)
        return {'results': [{'url': 'https://example.com/jobs', 'content': 'Python, APIs and evaluation'}]}
    tools.register(ToolDefinition('web_search', 'search', {'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query']}, search, read_only=True))
    class Stubborn:
        calls = 0
        async def chat(self, model, messages, tools):
            self.calls += 1
            if '[任务规划]' in messages[0]['content']:
                return {'content': json.dumps(PLAN)}
            if '[任务复核]' in messages[0]['content']:
                return {'content': '{"decision":"continue","gaps":[]}'}
            return {'tool_calls': [{'id': f'c{self.calls}', 'type': 'function', 'function': {'name': 'web_search', 'arguments': '{"query":"agent jobs"}'}}]}
    model = Stubborn()
    result = await Agent(model, tools, 8, 10, task=TaskConfig()).run('test', [{'role': 'user', 'content': '怎么找工作'}])
    assert executed == ['agent jobs'], executed
    assert result['content'] and result['steps'] <= 8
    assert result['task']['phase'] == 'finalize'
    assert result['task_status'] == 'partial'
    # Schema overhead can exhaust a smaller profile before the first tool.
    # Even then an uncooperative model must get a bounded, tool-free finish.
    class NoToolSpace(ContextBuilder):
        def fit(self, groups, current, schemas, config, **kwargs):
            if schemas:
                raise ContextTooLong('tool schemas cannot fit')
            return super().fit(groups, current, schemas, config, **kwargs)
    settings = load_test_settings({})
    executed.clear()
    limited = await Agent(Stubborn(), tools, 8, 10, task=TaskConfig()).run('test',
        [{'role': 'user', 'content': '怎么找工作'}], context=NoToolSpace(settings), model_config=settings.models['ollama'])
    assert not executed and limited['task_status'] == 'partial'
    assert limited['task']['stop_reason'] == 'context_budget' and limited['steps'] <= 3
    print('task runtime: ok')


if __name__ == '__main__':
    asyncio.run(check_task_runtime())
