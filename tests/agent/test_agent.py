import asyncio
import json
from pathlib import Path
from dataclasses import replace

import httpx

from tests.config.loader import load_test_settings
from x_claw.agent.react import Agent, AgentError
from x_claw.web.app import create_app
from x_claw.config.settings import Settings
from x_claw.models.client import ModelRegistry
from x_claw.tools.files import FileTools

async def check_agent(root: Path) -> None:
    calls = []
    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        calls.append(payload)
        if len(calls) == 1:
            message = {"role": "assistant", "content": None, "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"path": "answer.txt", "content": "42"})}}]}
        else:
            assert payload["messages"][-1]["role"] == "tool"
            message = {"role": "assistant", "content": "Done"}
        return httpx.Response(200, json={"choices": [{"message": message}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        io_log = root / "model_io.log"
        registry = ModelRegistry(replace(load_test_settings({}), model_io_log_file=io_log), client)
        result = await Agent(registry, FileTools(root), 3, 2).run("ollama", [{"role": "user", "content": "write answer"}])
        assert result["content"] == "Done" and result["steps"] == 2
        assert (root / "answer.txt").read_text() == "42"
        log_text = io_log.read_text(encoding="utf-8")
        assert log_text.count('"event": "request"') == 2
        assert log_text.count('"event": "response"') == 2
        assert '"role": "tool"' in log_text and '"content": "Done"' in log_text
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "tool_calls": [{"id": "x", "type": "function", "function": {"name": "list_files", "arguments": '{"path":"."}'}}]}}]}))) as client:
        try:
            await Agent(ModelRegistry(load_test_settings({}), client), FileTools(root), 1, 2).run("ollama", [{"role": "user", "content": "list"}])
        except AgentError as exc:
            assert "Maximum" in str(exc)
        else:
            raise AssertionError("step limit did not stop agent")
    class SlowModels:
        async def chat(self, model, messages, tools):
            await asyncio.sleep(0.1)
            return {"role": "assistant", "content": "late"}
    try:
        await Agent(SlowModels(), FileTools(root), 2, 0.01).run("ollama", [{"role": "user", "content": "wait"}])
    except AgentError as exc:
        assert "timed out" in str(exc)
    else:
        raise AssertionError("timeout did not stop agent")
    print("agent: ok")


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(check_agent(Path(directory) / "test_agent"))
