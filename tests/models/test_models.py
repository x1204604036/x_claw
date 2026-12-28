import asyncio
import json
from pathlib import Path
from dataclasses import replace
import tempfile

import httpx

from tests.config.loader import load_test_settings
from x_claw.agent.react import Agent, AgentError
from x_claw.web.app import create_app
from x_claw.config.settings import Settings
from x_claw.models.client import ModelRegistry
from x_claw.tools.files import FileTools

async def check_models() -> None:
    seen = []
    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "hello"}}]})
    with tempfile.TemporaryDirectory() as directory:
        io_log = Path(directory) / "model_io.log"
        settings = replace(load_test_settings({"QWEN_API_KEY": "test-key"}), model_io_log_file=io_log)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            registry = ModelRegistry(settings, client)
            assert {item["name"] for item in registry.available()} == {"ollama", "qwen"}
            assert (await registry.chat("qwen", [{"role": "user", "content": "hi"}]))["content"] == "hello"
            assert seen[0].headers["authorization"] == "Bearer test-key"
            assert seen[0].url.path.endswith("/chat/completions")
            other_log = Path(directory) / "other_model_io.log"
            ModelRegistry(replace(settings, model_io_log_file=other_log), client)
            await registry.chat("qwen", [{"role": "user", "content": "second call"}])
            await registry.chat("ollama", [{"role": "user", "content": "extract"}],
                                response_format={"type": "json_object"}, reasoning_effort="none")
        text = io_log.read_text(encoding="utf-8")
        assert '"messages": [{"role": "user", "content": "hi"}]' in text
        assert "second call" in text
        assert not other_log.exists() or "second call" not in other_log.read_text(encoding="utf-8")
        assert '"content": "hello"' in text
        assert "test-key" not in text
        assert json.loads(seen[0].content)["max_tokens"] == settings.models["qwen"].max_output_tokens
        assert "reasoning_effort" not in json.loads(seen[0].content)
        assert json.loads(seen[-1].content)["response_format"] == {"type": "json_object"}
        assert json.loads(seen[-1].content)["reasoning_effort"] == "none"
        await registry.aclose()
        io_log.unlink()  # Windows rejects deletion if the registry still holds the log open.
        default_config = Path(__file__).parents[2] / "x_claw/config/default.toml"
        base_env = {"DEFAULT_MODEL": "ollama", "DEFAULT_EMBEDDING": "none", "SEARCH_ENABLED": "false"}
        without_key = Settings.load(default_config, environ=base_env)
        hidden = ModelRegistry(replace(without_key, model_io_log_file=io_log))
        assert "deepseek" not in {item["name"] for item in hidden.available()}
        await hidden.aclose()
        deepseek = Settings.load(default_config, environ={
            **base_env, "DEFAULT_MODEL": "deepseek", "DEEPSEEK_API_KEY": "deepseek-test-key",
            "DEEPSEEK_MODEL": "deepseek-v4-pro", "DEEPSEEK_MAX_OUTPUT_TOKENS": "2048",
        })
        assert deepseek.default_model == "deepseek"
        assert without_key.models["deepseek"].model == "deepseek-flash"
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            registry = ModelRegistry(replace(deepseek, model_io_log_file=io_log), client)
            assert "deepseek" in {item["name"] for item in registry.available()}
            tools = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]
            assert (await registry.chat("deepseek", [{"role": "user", "content": "hi"}], tools))["content"] == "hello"
            assert str(seen[-1].url) == "https://api.deepseek.com/chat/completions"
            assert seen[-1].headers["authorization"] == "Bearer deepseek-test-key"
            payload = json.loads(seen[-1].content)
            assert payload["model"] == "deepseek-v4-pro"
            assert payload["max_tokens"] == 2048
            assert payload["tools"] == tools and payload["tool_choice"] == "auto"
            await registry.aclose()
    print("models: ok")


if __name__ == "__main__":
    asyncio.run(check_models())
