"""Offline URL import, SSRF, recovery, versioning and API integration checks."""
import asyncio
from dataclasses import replace
from pathlib import Path
import socket
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from tests.config.loader import load_test_settings
from x_claw.config.settings import KnowledgeConfig
from x_claw.knowledge.fetch import Fetched, URLFetcher, normalize_url, resolve_public
from x_claw.knowledge.parse import parse_page, chunks
from x_claw.knowledge.service import KnowledgeService
from x_claw.knowledge.store import KnowledgeStore
from x_claw.knowledge.tools import register_knowledge_tools
from x_claw.memory.store import SessionStore
from x_claw.tools.registry import ToolRegistry
from x_claw.web.app import create_app
from tests.knowledge.test_fetch import check_fetch


def page(body=None):
    return Fetched('https://example.com/article', (body or '''<html><head><title>知识库示例</title><meta name="author" content="Test"></head>
    <body><nav>导航广告不要保存</nav><article><h1>知识库接入指南</h1><p>导入操作需要先解析网页正文，再保存完整的来源信息与版本。
    我们使用中文关键词与语义混合检索，支持回答引用原文。</p><pre>print('hello')\nprint('world')</pre><script>恶意脚本</script></article></body></html>''').encode(), 'text/html')


def rejected(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError('Unsafe or invalid input accepted')


async def check_knowledge():
    check_fetch()
    for value in ('file:///etc/passwd', 'http://127.0.0.1/x', 'http://[::1]/', 'http://169.254.169.254/',
                  'http://10.0.0.1/', 'http://localhost/', 'https://user:password@example.com/',
                  'https://example.com:8080/', 'http://[::ffff:127.0.0.1]/', 'https://example.com/\r\nx', 'http://224.0.0.1/'):
        rejected(lambda: normalize_url(value))
    assert normalize_url('HTTPS://Example.COM:443/a#fragment') == 'https://example.com/a'
    with patch('socket.getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 80))]):
        rejected(lambda: resolve_public('example.com', 80))
    with patch('socket.getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 80)),
                                                   (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.1', 80))]):
        rejected(lambda: resolve_public('example.com', 80))
    parsed = parse_page(page())
    assert parsed.title == '知识库示例' and parsed.author == 'Test'
    assert '导航广告' not in parsed.content and '恶意脚本' not in parsed.content
    assert '# 知识库接入指南' in parsed.content and "print('hello')\nprint('world')" in parsed.content
    rejected(lambda: parse_page(page('<p>too short</p>')))
    rejected(lambda: parse_page(page('<p>'+'登录后可见。'*20+'</p><form><input type="password"></form>')))
    rejected(lambda: parse_page(page(), max_chars=40))
    pieces = chunks(('第一段：知识库导入原文。\n\n'*500))
    assert all(len(c['content']) <= 1600 for c in pieces) and len(pieces) > 1

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        session_store = SessionStore(root/'state.db')
        await session_store.initialize()
        config = KnowledgeConfig()
        store = KnowledgeStore(session_store, config)
        await store.initialize()
        service = KnowledgeService(store, config)
        service.fetcher.fetch = AsyncMock(return_value=page())
        first = await service.import_url('https://example.com/article')
        duplicate = await service.import_url('https://example.com/article#same')
        assert first['id'] == duplicate['id']
        assert await service.process_once()
        done = await store.job(first['id'])
        assert done['status'] == 'ready' and done['warning']
        rows = (await service.search('中文关键词'))['results']
        assert rows and rows[0]['document_id'] == done['document_id'] and rows[0]['url'].startswith('/knowledge?')
        assert not (await service.search('不存在的英语quuxzz'))['results']
        old = await store.read(done['document_id'])
        assert old['content'] == parsed.content
        assert old['content_hash'] and old['parser_version']
        again = await service.import_url('https://example.com/article')
        await service.process_once()
        assert (await store.job(again['id']))['status'] == 'unchanged'
        assert (await store.documents())[0]['versions'] == 1
        service.fetcher.fetch.return_value = page('<article><h1>新版文档</h1><p>'+'这是更新后的完整正文资料。'*10+'</p></article>')
        updated = await service.import_url('https://example.com/article')
        await service.process_once()
        assert (await store.documents())[0]['versions'] == 2
        assert (await store.read(done['document_id'], done['version_id']))['content'] == old['content']
        assert not (await service.search('中文关键词'))['results'], 'Old versions must not be searched'
        assert (await store.job(updated['id']))['version_id'] != done['version_id']
        other = await store.create_base('工作资料')
        assert not (await service.search('新版文档', other['id']))['results']

        # Persisted unfinished work requeues, safely surviving a new service instance.
        interrupted = await service.import_url('https://example.com/restart')
        await store.claim()
        restarted = KnowledgeStore(SessionStore(root/'state.db'), config)
        await restarted.initialize()
        assert (await restarted.job(interrupted['id']))['status'] == 'queued'
        service.fetcher.fetch.side_effect = ValueError('No article body')
        await service.process_once()
        assert (await store.job(interrupted['id']))['status'] == 'failed'
        await store.retry(interrupted['id'])
        service.fetcher.fetch.side_effect = TimeoutError('timeout')
        await service.process_once()
        assert (await store.job(interrupted['id']))['status'] == 'queued'
        await store.update_job(interrupted['id'], 'failed')

        registry = ToolRegistry()
        register_knowledge_tools(registry, service)
        import json
        read = json.loads(await registry.execute('knowledge_read', {'document_id': done['document_id'], 'version_id': done['version_id']}))
        assert read['ordinal'] == 0 and read['content'] == old['content']
        assert 'error' in json.loads(await registry.execute('knowledge_search', {'query': '', 'limit': 999}))
        from x_claw.agent.controller import TaskController
        from x_claw.config.settings import TaskConfig
        # Search evidence retains the exact version URL, including read results.
        state = {'observed': [], 'stale_rounds': 0, 'actions': {}, 'search_calls': 0, 'evidence': []}
        controller = TaskController(TaskConfig())
        controller.observe(state, [{'id':'kb1','name':'knowledge_read','arguments':{},'result':json.dumps(read)}])
        assert state['search_calls'] == 1 and state['evidence'][0]['source'] == read['url']
        assert await store.delete(done['document_id'])
        assert await store.read(done['document_id'], done['version_id']) is None
        assert not (await service.search('新版文档'))['results']

        # Embedding failure preserves the complete document with explicit degradation.
        embedder = SimpleNamespace(config=SimpleNamespace(base_url='http://model/v1', model='test',
            query_timeout_seconds=.1, min_similarity=.45), embed=AsyncMock(side_effect=RuntimeError('offline')))
        enriched = KnowledgeService(store, config, embedder)
        enriched.fetcher.fetch = AsyncMock(return_value=page())
        pending = await enriched.import_url('https://example.com/embedding')
        await enriched.process_once()
        assert 'Embedding' in (await store.job(pending['id']))['warning']
        assert (await store.job(pending['id']))['embedding_calls'] == 1
        assert (await enriched.search('中文关键词'))['results']

        # Semantic-only recall works without any overlapping query words.
        embedder.embed = AsyncMock(return_value=[1., 0., 0.])
        semantic_job = await enriched.import_url('https://example.com/semantic')
        await enriched.process_once()
        assert (await store.job(semantic_job['id']))['status'] == 'ready'
        assert (await enriched.search('unrelatedquery'))['results']
        # Admission is bounded before remote vector calls are made.
        limited = KnowledgeStore(session_store, replace(config, max_documents=1))
        limited_service = KnowledgeService(limited, limited.config, embedder)
        limited_service.fetcher.fetch = AsyncMock(return_value=page())
        calls = embedder.embed.await_count
        limited_job = await limited_service.import_url('https://example.com/over-limit')
        await limited_service.process_once()
        assert (await limited.job(limited_job['id']))['status'] == 'failed'
        assert embedder.embed.await_count == calls

    # Real application routes and background lifecycle, with only the remote fetch mocked.
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), database=root/'db', tool_root=root/'workspace',
            persona_dir=root/'persona', log_file=root/'app.log', model_io_log_file=root/'model.log',
            request_flow_log_file=root/'flow.log', default_embedding=None, persona_learning_enabled=False,
            skill_learning_enabled=False, memory_learning_enabled=False, task=TaskConfig(enabled=False),
            knowledge=KnowledgeConfig(enabled=True))
        # Retrieval must leave space for source excerpts alongside persona and
        # all tool schemas; the legacy 8K fixture is for short scripted replies.
        settings = replace(settings, models={name: replace(model, context_window_tokens=16384)
                                            for name, model in settings.models.items()})
        app = create_app(settings)
        app.state.knowledge.fetcher.fetch = AsyncMock(return_value=page())
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                assert (await client.get('/knowledge')).status_code == 200
                assert 'knowledge_import_url' in app.state.agent.tools.catalog
                assert (await client.post('/api/knowledge/imports', json={'url':'http://127.0.0.1/'})).status_code == 400
                assert (await client.post('/api/knowledge/imports', json={'url':'https://example.com/', 'knowledge_base_id':'missing'})).status_code == 400
                result = await client.post('/api/knowledge/imports', json={'url':'https://example.com/article'})
                assert result.status_code == 202
                job_id = result.json()['id']
                async with asyncio.timeout(5):
                    while True:
                        job = (await client.get('/api/knowledge/imports/'+job_id)).json()
                        if job['status'] in {'ready','failed'}:
                            break
                        await asyncio.sleep(.01)
                assert job['status'] == 'ready', job
                result = (await client.get('/api/knowledge/search', params={'query':'中文关键词'})).json()
                assert result['results']
                result = await client.get('/api/knowledge/documents/'+job['document_id'], params={'version_id':job['version_id']})
                assert result.status_code == 200 and result.json()['content'] == parsed.content
                assert (await client.get('/api/knowledge/search', params={'query':'x','limit':99})).status_code == 422
                assert (await client.delete('/api/knowledge/documents/'+job['document_id'])).status_code == 200
                assert not (await client.get('/api/knowledge/documents')).json()
                # Durable chat calls the same service and receives version links.
                import uuid
                session_id = (await client.post('/api/sessions')).json()['session_id']
                def tool(name, args):
                    return {'role':'assistant','content':None,'tool_calls':[{'id':str(uuid.uuid4()),'type':'function',
                        'function':{'name':name,'arguments':json.dumps(args)}}]}
                app.state.models.chat = AsyncMock(side_effect=[
                    tool('knowledge_import_url', {'url':'https://example.com/from-chat'}),
                    {'role':'assistant','content':'导入任务已接收，请在知识库页面查看进度。'}])
                result = await client.post('/api/sessions/'+session_id+'/chat', json={
                    'client_message_id':str(uuid.uuid4()),'content':'把 https://example.com/from-chat 存入默认知识库'})
                assert result.status_code == 200, result.text
                async with asyncio.timeout(5):
                    while not await app.state.knowledge.store.documents():
                        await asyncio.sleep(.01)
                app.state.models.chat = AsyncMock(side_effect=[tool('knowledge_search', {'query':'中文关键词'}),
                    {'role':'assistant','content':'根据知识库资料，支持中文关键词与语义混合检索。'}])
                result = await client.post('/api/sessions/'+session_id+'/chat', json={
                    'client_message_id':str(uuid.uuid4()),'content':'知识库里如何处理中文检索？'})
                assert result.status_code == 200, result.text
                assert '中文关键词' in result.json()['content']
                messages = app.state.models.chat.call_args_list[-1].args[1]
                assert any(m.get('role')=='tool' and '/knowledge?document=' in m.get('content','') for m in messages), [m for m in messages if m.get('role')=='tool']
    print('knowledge: ok')


if __name__ == '__main__':
    asyncio.run(check_knowledge())
