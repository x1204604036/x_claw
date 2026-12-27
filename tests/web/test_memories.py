"""Memory management over HTTP, including deletion from recall."""
import asyncio
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path

import httpx

from tests.config.loader import load_test_settings
from x_claw.web.app import create_app


async def check_memories_api() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        base = load_test_settings({"DEFAULT_MODEL": "ollama"})
        settings = replace(base, database=root / "sessions.db", tool_root=root / "tools", log_file=root / "app.log", model_io_log_file=root / "model.log", request_flow_log_file=root / "flow.log")
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                assert (await client.get('/api/sessions')).json()['sessions'] == []
                first = (await client.post('/api/sessions')).json()['session_id']
                second = (await client.post('/api/sessions')).json()['session_id']
                store = app.state.sessions.store
                for index, text in enumerate(('我叫Hunter', '<script>只是对话文字</script>')):
                    key = str(uuid.uuid4())
                    request = await store.begin_request(first, key)
                    await store.complete(first, request['id'], key, text, 'ollama', {'content': f'历史回答{index + 1}'})
                page = await client.get('/api/sessions', params={'limit': 1})
                assert page.status_code == 200, page.text
                listing = page.json()
                assert listing['total'] == 2 and listing['sessions'][0]['session_id'] == first
                assert listing['sessions'][0]['turn_count'] == 2 and listing['sessions'][0]['preview'] == '我叫Hunter'
                assert 'user_text' not in listing['sessions'][0], 'list endpoint must not return full conversation bodies'
                next_page = (await client.get('/api/sessions', params={'limit': 1, 'offset': 1})).json()
                assert next_page['sessions'][0]['session_id'] == second and next_page['sessions'][0]['turn_count'] == 0
                found = (await client.get('/api/sessions', params={'session_id': first[:12].upper()})).json()
                assert found['total'] == 1 and found['sessions'][0]['session_id'] == first
                assert (await client.get('/api/sessions', params={'session_id': "' OR 1=1 --"})).json()['total'] == 0
                assert (await client.get('/api/sessions', params={'limit': 0})).status_code == 422
                assert (await client.get('/api/sessions', params={'offset': -1})).status_code == 422
                history = (await client.get(f'/api/sessions/{first}')).json()
                assert [turn['user_text'] for turn in history['turns']] == ['我叫Hunter', '<script>只是对话文字</script>']
                for index in range(8):
                    key = str(uuid.uuid4())
                    request = await store.begin_request(first, key)
                    await store.complete(first, request['id'], key, f'后续问题{index}', 'ollama', {'content': f'后续回答{index}'})
                assert len((await client.get(f'/api/sessions/{first}')).json()['turns']) == settings.recent_turns
                full = (await client.get(f'/api/sessions/{first}/history', params={'limit': 3})).json()
                assert full['total'] == 10 and [turn['seq'] for turn in full['turns']] == [1, 2, 3]
                assert full['turns'][0]['user_text'] == '我叫Hunter'
                more = (await client.get(f'/api/sessions/{first}/history', params={'limit': 3, 'offset': 3})).json()
                assert [turn['seq'] for turn in more['turns']] == [4, 5, 6]
                assert (await client.get(f'/api/sessions/{second}/history')).json()['turns'] == []
                assert (await client.get(f'/api/sessions/{first}/history', params={'limit': 0})).status_code == 422
                assert (await client.get(f'/api/sessions/{uuid.uuid4()}/history')).status_code == 404
                assert (await client.get(f'/api/sessions/{uuid.uuid4()}')).status_code == 404
                await client.delete(f'/api/sessions/{second}')
                assert (await client.get('/api/sessions')).json()['total'] == 1
                added = await client.post("/api/memories", json={"category": "preference", "key": "language", "content": "Prefer Python"})
                assert added.status_code == 200, added.text
                memory_id = added.json()["id"]
                assert len((await client.get("/api/memories")).json()) == 1
                changed = await client.patch(f"/api/memories/{memory_id}", json={"content": "Prefer Rust"})
                assert changed.status_code == 200 and changed.json()["content"] == "Prefer Rust"
                assert (await client.delete(f"/api/memories/{memory_id}")).status_code == 200
                assert (await client.get("/api/memories")).json() == []
                deleted_rows = (await client.get("/api/memories?include_deleted=true")).json()
                assert len(deleted_rows) == 1 and deleted_rows[0]["id"] == memory_id
                assert deleted_rows[0]["deleted"] == 1 and deleted_rows[0]["content"] == ""
                assert (await client.delete(f"/api/memories/{memory_id}")).status_code == 404
                pinned = await client.post("/api/memories", json={"category": "preference", "key": "回答长度", "content": "回答简洁", "scope": "global"})
                assert pinned.status_code == 200 and pinned.json()["manual"] == 1
                assert pinned.json()["scope"] == "global"
                assert (await client.post("/api/memories", json={"key": "名字", "content": "小明", "scope": "global"})).status_code == 422
                assert (await client.get("/api/memories/jobs")).json() == []
                assert (await client.get("/api/memories/jobs/00000000-0000-0000-0000-000000000001")).status_code == 404
    print("memories/api: ok")


if __name__ == "__main__":
    asyncio.run(check_memories_api())
