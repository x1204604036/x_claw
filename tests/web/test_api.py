import asyncio
import json
from pathlib import Path

import httpx
from dataclasses import replace

from tests.config.loader import load_test_settings
from x_claw.agent.react import Agent, AgentError
from x_claw.web.app import create_app
from x_claw.config.settings import Settings
from x_claw.models.client import ModelRegistry
from x_claw.tools.files import FileTools

async def check_api(root: Path) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as model_client:
        settings = replace(load_test_settings({}), database=root / 'state.db', tool_root=root / "tools",
                           log_file=root / "app.log", model_io_log_file=root / "model_io.log",
                           request_flow_log_file=root / 'flow.log')
        app = create_app(settings, ModelRegistry(settings, model_client))
        assert not hasattr(app.state, "logger")
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                assert (await client.get("/")).status_code == 200
                page = (await client.get('/')).text
                assert '/static/chat-markdown.js' in page and '/static/vendor/markdown-it.min.js' in page
                renderer = await client.get('/static/chat-markdown.js')
                assert renderer.status_code == 200 and 'renderChatMessage' in renderer.text
                assert (await client.get('/static/vendor/markdown-it.min.js')).status_code == 200
                assert (await client.get("/api/models")).json()["default"] == "ollama"
                response = await client.post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}]})
                assert response.status_code == 200 and response.json()["content"] == "ok"
                assert (await client.post("/api/chat", json={"model": "missing", "messages": [{"role": "user", "content": "hi"}]})).status_code == 400
        logs = (root / "app.log").read_text()
        assert "path=/api/chat status=200" in logs and "path=/api/models status=200" in logs
        assert '"messages"' not in logs
        assert '"messages"' in (root / "model_io.log").read_text(encoding="utf-8")
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(503, json={"error": "unavailable"}))) as failed_model_client:
            failed_app = create_app(settings, ModelRegistry(settings, failed_model_client))
            async with failed_app.router.lifespan_context(failed_app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=failed_app), base_url="http://test") as client:
                    response = await client.post("/api/chat", json={"messages": [{"role": "user", "content": "fail"}]})
                    assert response.status_code == 502
        assert "chat failure" in (root / "app.log").read_text(encoding="utf-8")
    print("api/logging: ok")


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(check_api(Path(directory) / "test_api"))
