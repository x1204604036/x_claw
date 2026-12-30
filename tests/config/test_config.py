import asyncio
import json
from pathlib import Path
import tempfile

import httpx

from tests.config.loader import load_test_settings
from x_claw.agent.react import Agent, AgentError
from x_claw.web.app import create_app
from x_claw.config.settings import Settings
from x_claw.models.client import ModelRegistry
from x_claw.tools.files import FileTools

async def check_config() -> None:
    settings = load_test_settings()
    settings.validate()
    assert settings.models["ollama"].model
    assert settings.model_io_log_file.name == "model_io.log"
    assert load_test_settings({"OLLAMA_MODEL": "custom:1"}).models["ollama"].model == "custom:1"
    assert load_test_settings({"MEMORY_EXTRACT_TIMEOUT_SECONDS": "3"}).memory_extract_timeout_seconds == 3
    with tempfile.TemporaryDirectory() as directory:
        custom = Path(directory) / "custom.toml"
        # Exercise the production schema without depending on local API keys.
        source = (Path(__file__).parents[2] / "x_claw/config/default.toml").read_text().replace('[search]\nenabled = true', '[search]\nenabled = false')
        custom.write_text(source.replace('model = "qwen3.5:4b"', 'model = "file-model:2"'))
        assert Settings.load(custom, environ={"DEFAULT_MODEL": "ollama"}).models["ollama"].model == "file-model:2"
        assert Settings.load(environ={"X_CLAW_CONFIG": str(custom), "DEFAULT_MODEL": "ollama"}).models["ollama"].model == "file-model:2"
        assert Settings.load(custom, environ={"OLLAMA_MODEL": "override:3", "DEFAULT_MODEL": "ollama"}).models["ollama"].model == "override:3"
        local = Settings.load(custom, environ={"DEFAULT_MODEL": "ollama"})
        assert local.default_embedding == "ollama" and local.embedding.model == "qwen3-embedding:0.6b"
        online = Settings.load(custom, environ={"DEFAULT_MODEL": "ollama", "DEFAULT_EMBEDDING": "qwen", "QWEN_API_KEY": "test-key"})
        assert online.embedding.model == "text-embedding-v4" and online.embedding.api_key == "test-key"
        assert Settings.load(custom, environ={"DEFAULT_MODEL": "ollama", "DEFAULT_EMBEDDING": "none"}).embedding is None
        assert Settings.load(custom, environ={"DEFAULT_MODEL": "ollama", "OLLAMA_EMBEDDING_MODEL": "local-test"}).embedding.model == "local-test"
        try:
            Settings.load(custom, environ={"DEFAULT_MODEL": "ollama", "DEFAULT_EMBEDDING": "qwen"})
        except ValueError as exc:
            assert "API key missing" in str(exc)
        else:
            raise AssertionError("online embedding without a key was accepted")
        legacy = Path(directory) / "legacy.toml"
        legacy.write_text(source.split("[embeddings.qwen]")[0].replace("default_embedding = \"ollama\"\n", "").replace("[embeddings.ollama]", "[embedding]"))
        assert Settings.load(legacy, environ={"DEFAULT_MODEL": "ollama"}).embedding.model == "qwen3-embedding:0.6b"
    print("config: ok")


if __name__ == "__main__":
    asyncio.run(check_config())
