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


async def check_tracing() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), database=root / "sessions.db", tool_root=root / "tools",
                           log_file=root / "app.log", model_io_log_file=root / "model.log",
                           request_flow_log_file=root / "flow.log")
        call_count = 0
        secret = "sk-TESTSECRET123456789"

        def respond(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                calls = [
                    {"id": "read-1", "type": "function", "function": {"name": "list_files", "arguments": '{"path":"."}'}},
                    {"id": "write-1", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"path": "out.txt", "content": secret})}},
                    {"id": "missing-1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"missing.txt"}'}},
                ]
                return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "tool_calls": calls}}]})
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "done"}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as model_client:
            app = create_app(settings, ModelRegistry(settings, model_client))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    sid = (await client.post("/api/sessions")).json()["session_id"]
                    other_sid = (await client.post("/api/sessions")).json()["session_id"]
                    key = str(uuid.uuid4())
                    reply = await client.post(f"/api/sessions/{sid}/chat", json={"client_message_id": key, "content": f"save {secret} for user@example.com"})
                    assert reply.status_code == 200, reply.text
                    runs = (await client.get(f"/api/sessions/{sid}/runs")).json()["runs"]
                    assert len(runs) == 1 and runs[0]["status"] == "succeeded"
                    assert runs[0]["http_request_id"] == reply.headers["x-request-id"]
                    run_id = runs[0]["id"]
                    assert reply.json()["run_id"] == run_id
                    detail = (await client.get(f"/api/sessions/{sid}/runs/{run_id}")).json()
                    assert [step["kind"] for step in detail["steps"]] == ["context", "model", "tool", "tool", "tool", "model"]
                    assert detail["steps"][2]["id"] != detail["steps"][3]["id"]
                    assert detail["steps"][4]["status"] == "failed"
                    assert all(step["duration_ms"] is not None for step in detail["steps"])
                    assert secret not in json.dumps(detail)
                    assert "user@example.com" not in json.dumps(detail)
                    assert len([event for event in detail["events"] if event["event_type"] == "step_started"]) == 6
                    assert {event["payload"]["step_id"] for event in detail["events"] if event["event_type"] == "step_finished"} == {step["id"] for step in detail["steps"]}
                    assert (await client.get(f"/api/sessions/{other_sid}/runs/{run_id}")).status_code == 404
                    assert (await client.get(f"/api/sessions/{other_sid}/runs")).json()["runs"] == []
                    log = (root / "model.log").read_text(encoding="utf-8")
                    assert f'"run_id": "{run_id}"' in log and '"step_id":' in log
                    assert secret not in log
                    assert secret not in (root / "flow.log").read_text(encoding="utf-8")
                    with closing(sqlite3.connect(settings.database)) as db, db:
                        events = db.execute("SELECT payload FROM trace_events WHERE chat_request_id=?", (run_id,)).fetchall()
                        assert events and secret not in "".join(row[0] for row in events)
                    assert (await client.post(f"/api/sessions/{sid}/chat", json={"client_message_id": key, "content": f"save {secret} for user@example.com"})).json() == reply.json()
                    assert len((await client.get(f"/api/sessions/{sid}/runs")).json()["runs"]) == 1

        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(503, json={"error": "unavailable"}))) as failing_client:
            app = create_app(settings, ModelRegistry(settings, failing_client))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    sid = (await client.post("/api/sessions")).json()["session_id"]
                    reply = await client.post(f"/api/sessions/{sid}/chat", json={"client_message_id": str(uuid.uuid4()), "content": "fail"})
                    assert reply.status_code == 502
                    run = (await client.get(f"/api/sessions/{sid}/runs")).json()["runs"][0]
                    assert run["status"] == "failed" and run["finished_at"] is not None
                    steps = (await client.get(f"/api/sessions/{sid}/runs/{run['id']}")).json()["steps"]
                    assert steps[-1]["kind"] == "model" and steps[-1]["status"] == "failed" and steps[-1]["error"]

    print("run tracing: ok")


if __name__ == "__main__":
    asyncio.run(check_tracing())
