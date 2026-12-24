"""Real HTTP/session/worker flow, mocking only the external model server."""
import asyncio
import json
import re
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path

import httpx

from tests.config.loader import load_test_settings
from tests.skills.fixtures import listing_skill
from x_claw.models.client import ModelRegistry
from x_claw.web.app import create_app


async def check_skill_end_to_end():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), database=root / "sessions.db", tool_root=root / "tools", log_file=root / "app.log", model_io_log_file=root / "model.log", request_flow_log_file=root / "flow.log")
        for index in range(1, 5):
            folder = root / "tools" / f"folder-{index}"
            folder.mkdir(parents=True)
            (folder / f"result-{index}.txt").write_text("hello")
        def respond(request):
            body = json.loads(request.content)
            messages = body["messages"]
            if body.get("tools"):
                if messages[-1]["role"] == "user":
                    folder = re.search(r"folder-\d", messages[-1]["content"])[0]
                    answer = {"role": "assistant", "tool_calls": [{"id": "list", "type": "function", "function": {"name": "list_files", "arguments": json.dumps({"path": folder})}}]}
                else:
                    answer = {"role": "assistant", "content": messages[-1]["content"]}
            else:
                try:
                    payload = json.loads(messages[1]["content"])
                except ValueError:
                    payload = {}
                if "holdout" in payload:
                    content = {"approved": True, "matches_holdout": True, "parameterized": True, "no_new_permissions": True, "reason": "目录参数来自当前问题"}
                elif "training_experiences" in payload:
                    content = {"skill": listing_skill(), "evidence_ids": [row["id"] for row in payload["training_experiences"]]}
                else:
                    content = {"memories": []}
                answer = {"role": "assistant", "content": json.dumps(content, ensure_ascii=False)}
            return httpx.Response(200, json={"choices": [{"message": answer}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as model_client:
            app = create_app(settings, ModelRegistry(settings, model_client))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    session = (await client.post("/api/sessions")).json()["session_id"]
                    responses = []
                    for index in range(1, 4):
                        response = await client.post(f"/api/sessions/{session}/chat", json={"client_message_id": str(uuid.uuid4()), "content": f"今天列出文件 folder-{index}"})
                        assert response.status_code == 200, response.text
                        assert f"result-{index}.txt" in response.json()["content"]
                        responses.append(response.json())
                    job_id = responses[-1]["skill_job_id"]
                    async with asyncio.timeout(5):
                        while True:
                            job = (await client.get('/api/skills/jobs/' + job_id)).json()
                            if job["status"] in {"failed", "succeeded"}:
                                break
                            await asyncio.sleep(0.01)
                    assert job["result"]["outcome"] == "activated", job
                    learned = (await client.get('/api/skills')).json()[0]
                    assert learned["status"] == "active" and len(learned["source_ids"]) == 3
                    # Cache retries never produce another experience/job.
                    assert len((await client.get('/api/skills/experiences')).json()) == 3
            # Restart the application and prove a different session can use the learned skill.
            restarted = create_app(settings, ModelRegistry(settings, model_client))
            async with restarted.router.lifespan_context(restarted):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restarted), base_url="http://test") as client:
                    session = (await client.post('/api/sessions')).json()["session_id"]
                    response = await client.post(f'/api/sessions/{session}/chat', json={"client_message_id": str(uuid.uuid4()), "content": "列出文件 folder-4"})
                    assert response.status_code == 200, response.text
                    assert "result-4.txt" in response.json()["content"], "skill returned a cached result from an old directory"
                    assert response.json()["recalled_skills"][0]["name"] == "list_directory"
                    stateless = await client.post('/api/chat', json={"messages": [{"role": "user", "content": "列出文件 folder-4"}]})
                    assert stateless.status_code == 200, stateless.text
                    assert stateless.json()["recalled_skills"][0]["name"] == 'list_directory', 'stateless compatibility endpoint ignored enabled skills'
    print("skills/end-to-end: ok")


if __name__ == '__main__':
    asyncio.run(check_skill_end_to_end())
