"""Budget regressions: oversized tool results must not prevent the next model call."""
import asyncio
import copy
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from tests.config.loader import load_test_settings
from x_claw.context.builder import ContextBuilder, ContextTooLong


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.settings = load_test_settings({})
        self.builder = ContextBuilder(self.settings)
        self.model = replace(self.settings.models['ollama'], context_window_tokens=8192)

    def conversation(self, values):
        calls = [{'id': str(i), 'type': 'function', 'function': {'name': 'search', 'arguments': '{}'}} for i in range(len(values))]
        return [{'role': 'user', 'content': '北京天气'}, {'role': 'assistant', 'content': '', 'tool_calls': calls},
                *[{'role': 'tool', 'tool_call_id': str(i), 'content': v} for i, v in enumerate(values)]]

    def test_results_share_budget_preserve_json_sources_and_originals(self):
        raw = json.dumps({'query': '北京', 'results': [{'url': 'https://example.com/weather', 'title': '天气', 'content': '天气详情' * 4000}], 'truncated': False}, ensure_ascii=False)
        current = self.conversation([raw, raw])
        original = copy.deepcopy(current)
        messages, _ = self.builder.fit([], current, [], self.model)
        self.assertEqual(current, original)
        self.assertEqual([m['tool_call_id'] for m in messages if m['role'] == 'tool'], ['0', '1'])
        for m in messages:
            if m['role'] == 'tool':
                result = json.loads(m['content'])
                self.assertTrue(result['truncated'])
                self.assertEqual(result['results'][0]['url'], 'https://example.com/weather')
        self.assertLessEqual(self.builder.estimate(messages, []), 5529)
        self.assertGreaterEqual(len(messages[-1]['content']), len(messages[-2]['content']))

    def test_fixed_byte_limit_keeps_json_valid(self):
        b = ContextBuilder(replace(self.settings, max_tool_result_bytes=200))
        for value in [{'url': 'https://example.com', 'content': '中' * 1000}, {'items': ['中' * 1000]}]:
            clipped = b.clip_tool_result(json.dumps(value, ensure_ascii=False))
            self.assertLessEqual(len(clipped.encode()), 200)
            self.assertTrue(json.loads(clipped)['truncated'])

    def test_essential_input_still_rejected_with_budget_details(self):
        with self.assertRaisesRegex(ContextTooLong, r'budget=.*estimated='):
            self.builder.fit([], [{'role': 'user', 'content': 'x' * 30000}], [], self.model)

    def test_completed_old_rounds_are_evicted_as_pairs(self):
        current = [{'role': 'user', 'content': '查找天气并给出来源'}]
        for i in range(12):
            current.extend([
                {'role': 'assistant', 'content': '', 'tool_calls': [
                    {'id': f'call-{i}', 'type': 'function', 'function': {'name': 'search', 'arguments': '{"query":"北京天气"}'}}]},
                {'role': 'tool', 'tool_call_id': f'call-{i}', 'content': json.dumps({
                    'url': f'https://example.com/{i}', 'content': 'weather details ' * 500})},
            ])
        original = copy.deepcopy(current)
        model = replace(self.model, context_window_tokens=4096)
        diagnostics = {}
        messages, _ = self.builder.fit([], current, [], model, budget_diagnostics=diagnostics)
        self.assertEqual(current, original)
        self.assertLessEqual(self.builder.estimate(messages, []), 2252)
        calls = [c['id'] for m in messages for c in m.get('tool_calls', [])]
        results = [m['tool_call_id'] for m in messages if m['role'] == 'tool']
        self.assertEqual(calls, results)
        self.assertIn('call-11', calls)
        self.assertNotIn('call-0', calls)
        self.assertEqual(messages[1], current[0])
        self.assertGreater(diagnostics['omitted_tool_rounds'], 0)
        self.assertIn('omitted', messages[0]['content'])
        # Full-load validation must never pass by silently removing evidence.
        with self.assertRaises(ContextTooLong):
            self.builder.fit([], current, [], model, truncate_tools=False)

    def test_minimal_tool_marker_fits_without_breaking_json(self):
        from x_claw.context.tool_results import clip
        for raw in ['中' * 100, json.dumps({'data': 'x' * 100})]:
            clipped = clip(raw, 18)
            self.assertLessEqual(len(clipped.encode()), 18)
            self.assertEqual(json.loads(clipped), {'truncated': True})

    def test_parallel_calls_evicted_together_and_user_messages_preserved(self):
        current = self.conversation(['x' * 3000, 'y' * 3000])
        current += [{'role': 'user', 'content': '继续查找'}]
        current += [{'role': 'assistant', 'content': '', 'tool_calls': [
            {'id': 'new', 'type': 'function', 'function': {'name': 'search', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': 'new', 'content': 'z' * 4000}]
        model = replace(self.model, context_window_tokens=2400, max_output_tokens=100)
        messages, _ = self.builder.fit([], current, [], model)
        self.assertEqual([m['tool_call_id'] for m in messages if m['role'] == 'tool'], ['new'])
        self.assertIn({'role': 'user', 'content': '继续查找'}, messages)

    def test_incomplete_tool_round_cannot_be_evicted(self):
        current = self.conversation(['x' * 2000, 'y' * 2000])
        # The first assistant declared two calls, but only one has a result.
        current.pop()
        for i in range(5):
            current += [{'role': 'assistant', 'content': '', 'tool_calls': [
                {'id': f'new-{i}', 'type': 'function', 'function': {'name': 'search', 'arguments': '{}'}}]},
                {'role': 'tool', 'tool_call_id': f'new-{i}', 'content': 'z' * 4000}]
        messages, _ = self.builder.fit([], current, [], replace(self.model, context_window_tokens=4096))
        first = next(m for m in messages if m.get('tool_calls'))
        self.assertEqual([call['id'] for call in first['tool_calls']], ['0', '1'])
        self.assertTrue(any(m.get('tool_call_id') == '0' for m in messages))
        self.assertTrue(any(m.get('tool_call_id') == 'new-4' for m in messages))

    def test_local_tokenizer_selected_and_missing_file_falls_back(self):
        from tokenizers import Tokenizer, models, pre_tokenizers
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'tokenizer.json'
            tokenizer = Tokenizer(models.WordLevel({'[UNK]': 0, 'hello': 1}, unk_token='[UNK]'))
            tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
            tokenizer.save(str(path))
            model = replace(self.model, tokenizer_path=str(path))
            messages = [{'role': 'user', 'content': 'hello ' * 1000}]
            self.assertLess(self.builder.estimate(messages, [], model), 1500)
            self.assertGreater(self.builder.estimate(messages, []), 6000)
            missing = replace(model, tokenizer_path=str(path) + '.missing')
            self.assertEqual(self.builder.estimate(messages, [], missing), self.builder.estimate(messages, []))




class BudgetAgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_profile_save_uses_model_tokens_and_rejects_real_overflow(self):
        import httpx
        from tokenizers import Tokenizer, models, pre_tokenizers
        from x_claw.models.client import ModelRegistry
        from x_claw.persona.schema import render_document
        from x_claw.web.app import create_app
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'tokenizer.json'
            tokenizer = Tokenizer(models.WordLevel({'[UNK]': 0, 'hello': 1}, unk_token='[UNK]'))
            tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
            tokenizer.save(str(path))
            base = load_test_settings({})
            config = replace(base.models['ollama'], context_window_tokens=4096, tokenizer_path=str(path))
            settings = replace(base, models={'ollama': config}, database=root / 'state.db',
                tool_root=root / 'tools', log_file=root / 'app.log', model_io_log_file=root / 'model.log',
                request_flow_log_file=root / 'flow.log')
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(500))) as client:
                registry = ModelRegistry(settings, client)
                app = create_app(settings, registry)
                # Use the real lifespan so log files and clients are released
                # before TemporaryDirectory cleanup (required on Windows).
                async with app.router.lifespan_context(app):
                    persona = app.state.persona
                    state = await persona.snapshot()
                    saved = await persona.update('user', render_document('user', {'preferred_name': 'Hunter'}),
                                                 expected_revision=state['user']['revision'])
                    self.assertEqual(saved['fields']['preferred_name'], 'Hunter')
                    large = {f'extra.topic{i}': 'hello ' * 90 for i in range(10)}
                    with self.assertRaisesRegex(ValueError, 'Profile exceeds model input budget'):
                        await persona.update('user', render_document('user', large), expected_revision=saved['revision'])
                    self.assertEqual((await persona.snapshot())['user']['fields']['preferred_name'], 'Hunter')

    async def test_next_model_call_and_durable_resume_keep_full_evidence(self):
        import httpx
        from x_claw.agent.react import Agent
        from x_claw.agent.runtime import RunRuntime, RunSuspended
        from x_claw.memory.store import SessionStore
        from x_claw.models.client import ModelRegistry
        from x_claw.tools.registry import ToolDefinition, ToolRegistry
        raw = {'url': 'https://example.com/weather', 'content': '天气详情' * 10000}
        rounds = 6
        for durable in (False, True):
            with self.subTest(durable=durable), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                settings = replace(load_test_settings({}), database=root / 'state.db', model_io_log_file=root / 'io.log')
                builder = ContextBuilder(settings)
                tools = ToolRegistry()
                executions = []
                async def search():
                    executions.append(True)
                    return raw
                tools.register(ToolDefinition('search', 'search', {'type': 'object', 'properties': {}}, search, read_only=True))
                requests = []
                def respond(request):
                    body = json.loads(request.content)
                    requests.append(body)
                    if len(requests) > 1:
                        result = json.loads(body['messages'][-1]['content'])
                        self.assertTrue(result['truncated'])
                        self.assertEqual(result['url'], raw['url'])
                        self.assertLess(len(result['content']), len(raw['content']))
                    if len(requests) <= rounds:
                        message = {'role': 'assistant', 'content': '', 'tool_calls': [{'id': f'call-{len(requests)}', 'type': 'function', 'function': {'name': 'search', 'arguments': '{}'}}]}
                    else:
                        message = {'role': 'assistant', 'content': '已取得部分天气资料'}
                    return httpx.Response(200, json={'choices': [{'message': message, 'finish_reason': 'stop'}], 'usage': {'prompt_tokens': 1000, 'completion_tokens': 30}})
                async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                    models = ModelRegistry(settings, client)
                    agent = Agent(models, tools, 8, 10)
                    runtime = None
                    if durable:
                        store = SessionStore(settings.database)
                        await store.initialize()
                        sid = (await store.create_session())['session_id']
                        rid = (await store.begin_request(sid, 'budget'))['id']
                        await store.start_run(sid, rid, 'ollama', 'weather', None)
                        runtime = RunRuntime(store, rid, tools, [{'tool': 'search', 'action': 'approve'}])
                    options = dict(context=builder, model_config=replace(settings.models['ollama'], context_window_tokens=4096), runtime=runtime)
                    suspensions = 0
                    while True:
                        try:
                            answer = await agent.run('ollama', [{'role': 'user', 'content': '天气'}], **options)
                            break
                        except RunSuspended as exc:
                            self.assertEqual(exc.status, 'waiting_approval')
                            self.assertTrue(durable)
                            suspensions += 1
                            self.assertLessEqual(suspensions, rounds)
                            pending = next(row for row in await runtime.ledger() if row['status'] == 'pending')
                            await runtime.approve(pending['execution_id'])
                    self.assertEqual(answer['content'], '已取得部分天气资料')
                    self.assertEqual(len(requests), rounds + 1)
                    self.assertEqual(len(executions), rounds)
                    self.assertEqual(len(answer['tool_calls']), rounds)
                    for event in answer['tool_calls']:
                        self.assertEqual(json.loads(event['result']), raw)
                    if durable:
                        state = await runtime.load()
                        self.assertEqual(json.loads(state['conversation'][-1]['content']), raw)
                        self.assertEqual(len([m for m in state['conversation'] if m['role'] == 'tool']), rounds)
                        stored = await store._call(lambda db: db.execute('SELECT result FROM tool_executions WHERE run_id=?', (rid,)).fetchall())
                        self.assertEqual(len(stored), rounds)
                        self.assertTrue(all(json.loads(row[0]) == raw for row in stored))
                    await models.aclose()
                    log = settings.model_io_log_file.read_text()
                    self.assertIn('"event": "token_usage"', log)
                    self.assertIn('"actual_prompt_tokens": 1000', log)


async def check_budget():
    # Async tests own an event loop; run them outside the suite runner's loop.
    def run():
        suite = unittest.TestSuite([unittest.defaultTestLoader.loadTestsFromTestCase(cls) for cls in (BudgetTests, BudgetAgentTests)])
        return unittest.TextTestRunner().run(suite)
    result = await asyncio.to_thread(run)
    assert result.wasSuccessful(), 'context budget regressions failed'


if __name__ == '__main__':
    asyncio.run(check_budget())
