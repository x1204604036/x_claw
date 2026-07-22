from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class ProviderConfig:
    name: str
    base_url: str
    model: str
    api_key_env: str | None = None
    temperature: float = 0.7
    timeout: float = 120.0
    think: bool = False


@dataclass(frozen=True, slots=True)
class AppConfig:
    default_provider: str = "qwen"
    max_steps: int = 10
    max_context_messages: int = 40
    max_context_tokens: int = 12000
    summary_max_chars: int = 4000
    memory_search_limit: int = 5
    skill_directories: tuple[Path, ...] = (Path("workspace/skills"),)
    max_selected_skills: int = 3
    workspace: Path = Path("workspace")
    tool_workspace: Path = Path(".")
    tool_timeout_seconds: float = 30.0
    max_tool_result_chars: int = 20000
    max_file_read_bytes: int = 1024 * 1024
    max_search_results: int = 100
    tool_policy: dict[str, str] = field(
        default_factory=lambda: {
            "calculator": "allow",
            "list_files": "allow",
            "read_file": "allow",
            "file_info": "allow",
            "search_text": "allow",
            "write_file": "ask",
            "shell": "deny",
        }
    )
    providers: dict[str, ProviderConfig] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path | None = None) -> "AppConfig":
        config_path = Path(path or os.getenv("X_CLAW_CONFIG", "config.toml"))
        raw: dict[str, Any] = {}
        if config_path.exists():
            with config_path.open("rb") as stream:
                raw = tomllib.load(stream)

        defaults = _default_provider_data()
        configured = raw.get("providers", {})
        providers: dict[str, ProviderConfig] = {}
        for name, values in defaults.items():
            merged = {**values, **configured.get(name, {})}
            providers[name] = ProviderConfig(name=name, **merged)

        default_provider = os.getenv(
            "X_CLAW_PROVIDER", raw.get("default_provider", "qwen")
        ).lower()
        if default_provider not in providers and default_provider != "fake":
            supported = ", ".join([*providers, "fake"])
            raise ValueError(f"未知 Provider: {default_provider}；支持: {supported}")

        base_dir = config_path.parent.resolve() if config_path.exists() else Path.cwd().resolve()
        raw_skill_dirs = raw.get("skill_directories", ["./workspace/skills"])
        if not isinstance(raw_skill_dirs, list) or not all(
            isinstance(item, str) for item in raw_skill_dirs
        ):
            raise ValueError("skill_directories 必须是字符串数组")
        skill_directories = tuple(
            _resolve_from(base_dir, item) for item in raw_skill_dirs
        )
        tool_policy = raw.get("tool_policy", _default_tool_policy())
        if not isinstance(tool_policy, dict) or not all(
            isinstance(name, str) and action in {"allow", "ask", "deny"}
            for name, action in tool_policy.items()
        ):
            raise ValueError("tool_policy 必须是工具名到 allow/ask/deny 的映射")

        return cls(
            default_provider=default_provider,
            max_steps=int(raw.get("max_steps", 10)),
            max_context_messages=int(raw.get("max_context_messages", 40)),
            max_context_tokens=int(raw.get("max_context_tokens", 12000)),
            summary_max_chars=int(raw.get("summary_max_chars", 4000)),
            memory_search_limit=int(raw.get("memory_search_limit", 5)),
            skill_directories=skill_directories,
            max_selected_skills=int(raw.get("max_selected_skills", 3)),
            workspace=_resolve_from(
                base_dir,
                os.getenv("X_CLAW_WORKSPACE", raw.get("workspace", "./workspace")),
            ),
            tool_workspace=_resolve_from(
                base_dir,
                str(raw.get("tool_workspace", ".")),
            ),
            tool_timeout_seconds=float(raw.get("tool_timeout_seconds", 30.0)),
            max_tool_result_chars=int(raw.get("max_tool_result_chars", 20000)),
            max_file_read_bytes=int(raw.get("max_file_read_bytes", 1024 * 1024)),
            max_search_results=int(raw.get("max_search_results", 100)),
            tool_policy=dict(tool_policy),
            providers=providers,
        )


def _default_provider_data() -> dict[str, dict[str, Any]]:
    return {
        "qwen": {
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "model": "qwen3.6-plus",
            "api_key_env": "DASHSCOPE_API_KEY",
            "temperature": 0.7,
            "timeout": 120.0,
            "think": False,
        },
        "openai": {
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o",
            "api_key_env": "OPENAI_API_KEY",
            "temperature": 0.7,
            "timeout": 120.0,
            "think": False,
        },
        "ollama": {
            "base_url": "http://localhost:11434",
            "model": "qwen2.5:3b",
            "api_key_env": None,
            "temperature": 0.7,
            "timeout": 120.0,
            "think": False,
        },
    }


def _resolve_from(base_dir: Path, value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path.resolve()


def _default_tool_policy() -> dict[str, str]:
    return {
        "calculator": "allow",
        "list_files": "allow",
        "read_file": "allow",
        "file_info": "allow",
        "search_text": "allow",
        "write_file": "ask",
        "shell": "deny",
    }
