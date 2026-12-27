import asyncio
import json
from pathlib import Path
from dataclasses import replace

import httpx
from x_claw.context.builder import ContextBuilder

from tests.config.loader import load_test_settings
from x_claw.agent.react import Agent, AgentError
from x_claw.web.app import create_app
from x_claw.config.settings import Settings
from x_claw.models.client import ModelRegistry
from x_claw.tools.files import FileTools

async def check_agent(root: Path) -> None:
    class EmptyFirst:
        calls = 0
        async def chat(self, model, messages, tools):
            self.calls += 1
            return {'content': '' if self.calls == 1 else '你叫Hunter'}
    result = await Agent(EmptyFirst(), FileTools(root), 2, 2).run('ollama', [{'role': 'user', 'content': '我叫什么'}])
    assert result['content'] == '你叫Hunter' and result['steps'] == 2
    try:
        await Agent(EmptyFirst(), FileTools(root), 1, 2).run('ollama', [{'role': 'user', 'content': '我叫什么'}])
    except AgentError as exc:
        assert 'Maximum' in str(exc)
    else:
        raise AssertionError('empty-response retries must obey the model step limit')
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
        await registry.aclose()
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "tool_calls": [{"id": "x", "type": "function", "function": {"name": "list_files", "arguments": '{"path":"."}'}}]}}]}))) as client:
        registry = ModelRegistry(load_test_settings({}), client)
        try:
            await Agent(registry, FileTools(root), 1, 2).run("ollama", [{"role": "user", "content": "list"}])
        except AgentError as exc:
            assert "Maximum" in str(exc)
        else:
            raise AssertionError("step limit did not stop agent")
        finally:
            await registry.aclose()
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
    class LargeToolModels:
        def __init__(self):
            self.calls = 0
        async def chat(self, model, messages, tools):
            self.calls += 1
            if self.calls == 1:
                return {"role": "assistant", "tool_calls": [{"id": "read-1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"large.txt"}'}}]}
                assert messages[-1]["role"] == "tool" and "已截断" in messages[-1]["content"]
            return {"role": "assistant", "content": "read complete"}
    (root / "large.txt").write_text("x" * 1000)
    settings = replace(load_test_settings({}), max_tool_result_bytes=100)
    large_models = LargeToolModels()
    hook_calls = []
    async def before_tool():
        hook_calls.append(True)
    result = await Agent(large_models, FileTools(root), 3, 2).run("ollama", [{"role": "user", "content": "read"}], context=ContextBuilder(settings), model_config=settings.models["ollama"], before_tool=before_tool)
    assert result["content"] == "read complete" and len(hook_calls) == 1
    print("agent: ok")


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(check_agent(Path(directory) / "test_agent"))
