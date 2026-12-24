"""A turn uses one persona snapshot, even when files change between tool steps."""
import asyncio
import tempfile
from pathlib import Path

from tests.config.loader import load_test_settings
from x_claw.agent.react import Agent
from x_claw.context.builder import ContextBuilder
from x_claw.memory.store import SessionStore
from x_claw.persona.schema import render_document
from x_claw.persona.store import PersonaStore
from x_claw.tools.registry import ToolRegistry, ToolDefinition


async def check_persona_runtime():
    with tempfile.TemporaryDirectory() as directory:
        sessions = SessionStore(Path(directory) / 'sessions.db')
        await sessions.initialize()
        store = PersonaStore(Path(directory) / 'persona', sessions, max_prompt_bytes=1600)
        await store.initialize()
        first = await store.snapshot()
        await store.update('soul', render_document('soul', {'name': '小爪'}, ''), expected_revision=first['soul']['revision'])
        before = await store.snapshot()
        settings = load_test_settings({})
        tools = ToolRegistry()
        async def change_profile():
            current = await store.snapshot()
            await store.update('soul', render_document('soul', {'name': '小猫'}, ''), expected_revision=current['soul']['revision'])
            return {'changed': True}
        tools.register(ToolDefinition('change_profile', 'change test profile', {'type': 'object'}, change_profile))
        class Models:
            async def chat(self, model, messages, schemas):
                assert '小爪' in messages[0]['content'] and '小猫' not in messages[0]['content'], 'persona snapshot changed inside the same turn'
                if messages[-1]['role'] == 'user':
                    return {'tool_calls': [{'id': 'change', 'function': {'name': 'change_profile', 'arguments': '{}'}}]}
                return {'content': '我是小爪'}
        result = await Agent(Models(), tools, 3, 5).run('ollama', [{'role': 'user', 'content': '你叫什么？'}], context=ContextBuilder(settings), model_config=settings.models['ollama'], persona=before)
        assert result['content'] == '我是小爪'
        assert (await store.snapshot())['soul']['fields']['name'] == '小猫'
        # Common legacy memory topics cannot contradict an explicitly maintained profile.
        snap = await store.snapshot()
        await store.update('user', render_document('user', {'preferred_name': '小林'}, ''), expected_revision=snap['user']['revision'])
        diagnostics = {}
        messages, _ = ContextBuilder(settings).fit([], [{'role': 'user', 'content': '我叫什么'}], [], settings.models['ollama'], persona=await store.snapshot(),
            memories=[{'id': 'old', 'memory_key': '我的名字', 'content': '我的名字是小明', 'scope': 'personal', 'priority': 1}], memory_diagnostics=diagnostics)
        assert '小明' not in str(messages)
        assert diagnostics['excluded'][0]['reason'] == 'covered_by_profile'
    print('persona/runtime: ok')


if __name__ == '__main__':
    asyncio.run(check_persona_runtime())
