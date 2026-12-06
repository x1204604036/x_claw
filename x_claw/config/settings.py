"""Load application settings from TOML, then apply environment overrides."""
from dataclasses import dataclass
from pathlib import Path
import os
import tomllib


DEFAULT_CONFIG = Path(__file__).with_name("default.toml")


@dataclass(frozen=True)
class ModelConfig:
    model: str
    base_url: str
    api_key: str = ""


@dataclass(frozen=True)
class Settings:
    models: dict[str, ModelConfig]
    default_model: str
    tool_root: Path
    log_file: Path
    model_io_log_file: Path
    max_steps: int
    agent_timeout_seconds: float

    @classmethod
    def load(cls, path: str | Path | None = None, environ: dict[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        config_path = Path(path or env.get("X_CLAW_CONFIG") or DEFAULT_CONFIG).expanduser().resolve()
        with config_path.open("rb") as stream:
            data = tomllib.load(stream)
        app = data["app"]
        models = {}
        for name, definition in data["models"].items():
            prefix = name.upper()
            key_env = definition.get("api_key_env")
            models[name] = ModelConfig(
                model=env.get(f"{prefix}_MODEL", definition["model"]),
                base_url=env.get(f"{prefix}_BASE_URL", definition["base_url"]),
                api_key=env.get(key_env, "") if key_env else definition.get("api_key", ""),
            )
        settings = cls(
            models=models,
            default_model=env.get("DEFAULT_MODEL", app["default_model"]),
            tool_root=Path(env.get("TOOL_ROOT", data["tools"]["root"])).expanduser(),
            log_file=Path(env.get("LOG_FILE", data["logging"]["file"])).expanduser(),
            model_io_log_file=Path(env.get("MODEL_IO_LOG_FILE", data["logging"]["model_io_file"])).expanduser(),
            max_steps=int(env.get("MAX_STEPS", app["max_steps"])),
            agent_timeout_seconds=float(env.get("AGENT_TIMEOUT_SECONDS", app["agent_timeout_seconds"])),
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        if self.max_steps < 1 or self.agent_timeout_seconds <= 0:
            raise ValueError("MAX_STEPS and AGENT_TIMEOUT_SECONDS must be positive")
        if not self.models or self.default_model not in self.models:
            raise ValueError("DEFAULT_MODEL must name a configured model")
        if self.log_file.resolve() == self.model_io_log_file.resolve():
            raise ValueError("Application and model I/O logs must use different files")
        if not self.models[self.default_model].api_key:
            raise ValueError("Default model is unavailable: API key missing")
        for name, model in self.models.items():
            if not model.model or not model.base_url:
                raise ValueError(f"Model {name} needs model and base_url")
