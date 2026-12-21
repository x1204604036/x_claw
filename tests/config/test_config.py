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
        source = (Path(__file__).parents[2] / "x_claw/config/default.toml").read_text()
        custom.write_text(source.replace('model = "qwen3.5:4b"', 'model = "file-model:2"'))
        assert Settings.load(custom, environ={"DEFAULT_MODEL": "ollama"}).models["ollama"].model == "file-model:2"
        assert Settings.load(environ={"X_CLAW_CONFIG": str(custom), "DEFAULT_MODEL": "ollama"}).models["ollama"].model == "file-model:2"
        assert Settings.load(custom, environ={"OLLAMA_MODEL": "override:3", "DEFAULT_MODEL": "ollama"}).models["ollama"].model == "override:3"
    print("config: ok")


if __name__ == "__main__":
    asyncio.run(check_config())
