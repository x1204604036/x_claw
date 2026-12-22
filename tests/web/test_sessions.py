import asyncio
import json
import sqlite3
from contextlib import closing
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path

import httpx

from tests.config.loader import load_test_settings
from x_claw.models.client import ModelRegistry
from x_claw.web.app import create_app


async def check_sessions() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), database=root / "sessions.db", tool_root=root / "tools", log_file=root / "app.log", model_io_log_file=root / "model.log")
        calls = []
        def respond(request):
            body = __import__("json").loads(request.content)
            if not body.get("tools"):
                return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": '{"memories":[]}'}}]})
            calls.append(body)
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": f"answer-{len(calls)}"}}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as model_client:
            app = create_app(settings, ModelRegistry(settings, model_client))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    first = (await client.post("/api/sessions")).json()["session_id"]
                    second = (await client.post("/api/sessions")).json()["session_id"]
                    key = str(uuid.uuid4())
                    body = {"client_message_id": key, "model": "ollama", "content": "hello"}
                    reply = await client.post(f"/api/sessions/{first}/chat", json=body)
                    assert reply.status_code == 200 and reply.json()["content"] == "answer-1"
                    repeat = await client.post(f"/api/sessions/{first}/chat", json=body)
                    assert repeat.json() == reply.json() and len(calls) == 1
                    another = await client.post(f"/api/sessions/{first}/chat", json={"client_message_id": str(uuid.uuid4()), "content": "again"})
                    assert another.status_code == 200 and len(calls) == 2
                    assert any(message.get("content") == "hello" for message in calls[1]["messages"])
                    assert (await client.get(f"/api/sessions/{second}")).json()["turns"] == []
                    assert len((await client.get(f"/api/sessions/{first}")).json()["turns"]) == 2
            restarted = create_app(settings, ModelRegistry(settings, model_client))
            async with restarted.router.lifespan_context(restarted):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restarted), base_url="http://test") as client:
                    assert len((await client.get(f"/api/sessions/{first}")).json()["turns"]) == 2
                    assert (await client.delete(f"/api/sessions/{first}")).status_code == 200
                    assert (await client.get(f"/api/sessions/{first}")).status_code == 404
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(503, json={"error": "offline"}))) as failed_model_client:
            failed_app = create_app(settings, ModelRegistry(settings, failed_model_client))
            async with failed_app.router.lifespan_context(failed_app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=failed_app), base_url="http://test") as client:
                    sid = (await client.post("/api/sessions")).json()["session_id"]
                    body = {"client_message_id": str(uuid.uuid4()), "content": "write something"}
                    before = (await client.get(f"/api/sessions/{sid}")).json()["last_active_at"]
                    assert (await client.post(f"/api/sessions/{sid}/chat", json=body)).status_code == 502
                    assert (await client.post(f"/api/sessions/{sid}/chat", json=body)).status_code == 409
                    state = (await client.get(f"/api/sessions/{sid}")).json()
                    assert state["turns"] == [] and state["last_active_at"] == before
        tool_calls = []
        def tool_respond(request):
            payload = json.loads(request.content)
            if not payload.get("tools"):
                return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": '{"memories":[]}'}}]})
            tool_calls.append(payload)
            if len(tool_calls) == 1:
                message = {"role": "assistant", "tool_calls": [{"id": "write-1", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"path": "once.txt", "content": "written once"})}}]}
            else:
                message = {"role": "assistant", "content": "saved"}
            return httpx.Response(200, json={"choices": [{"message": message}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(tool_respond)) as tool_model_client:
            tool_app = create_app(settings, ModelRegistry(settings, tool_model_client))
            async with tool_app.router.lifespan_context(tool_app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=tool_app), base_url="http://test") as client:
                    sid = (await client.post("/api/sessions")).json()["session_id"]
                    body = {"client_message_id": str(uuid.uuid4()), "content": "save"}
                    first = await client.post(f"/api/sessions/{sid}/chat", json=body)
                    replay = await client.post(f"/api/sessions/{sid}/chat", json=body)
                    assert first.status_code == 200 and replay.json() == first.json()
                    assert len(tool_calls) == 2 and (root / "tools/once.txt").read_text() == "written once"
                    with closing(sqlite3.connect(settings.database)) as db, db:
                        assert db.execute("SELECT side_effect_started FROM chat_requests WHERE session_id=?", (sid,)).fetchone()[0] == 1
    print("sessions/api: ok")


if __name__ == "__main__":
    asyncio.run(check_sessions())
