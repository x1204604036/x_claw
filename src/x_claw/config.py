from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .agents.spec import AgentSpec


@dataclass(frozen=True, slots=True)
class ProviderConfig:
    name: str
    base_url: str
    model: str
    models: tuple[str, ...] = ()
    api_key_env: str | None = None
    temperature: float = 0.7
    timeout: float = 120.0
    think: bool = False
    max_retries: int = 2
    retry_base_seconds: float = 0.5
    retry_max_seconds: float = 4.0
    input_cost_per_million: float = 0.0
    output_cost_per_million: float = 0.0

    def __post_init__(self) -> None:
        configured_models = self.models or (self.model,)
        if not all(isinstance(item, str) and item.strip() for item in configured_models):
            raise ValueError(f"Provider {self.name} models 必须是非空字符串数组")
        normalized_models = tuple(dict.fromkeys(item.strip() for item in configured_models))
        if self.model not in normalized_models:
            raise ValueError(
                f"Provider {self.name} 默认模型 {self.model!r} 不在 models 中"
            )
        object.__setattr__(self, "models", normalized_models)
        if self.timeout <= 0:
            raise ValueError(f"Provider {self.name} timeout 必须大于 0")
        if self.max_retries < 0:
            raise ValueError(f"Provider {self.name} max_retries 不能小于 0")
        if self.retry_base_seconds < 0 or self.retry_max_seconds < 0:
            raise ValueError(f"Provider {self.name} 重试等待时间不能小于 0")
        if self.input_cost_per_million < 0 or self.output_cost_per_million < 0:
            raise ValueError(f"Provider {self.name} Token 价格不能小于 0")


@dataclass(frozen=True, slots=True)
class AppConfig:
    default_provider: str = "qwen"
    max_steps: int = 10
    max_context_messages: int = 40
    max_context_tokens: int = 12000
    summary_max_chars: int = 4000
    memory_search_limit: int = 5
    memory_keyword_weight: float = 0.35
    memory_vector_weight: float = 0.35
    memory_importance_weight: float = 0.20
    memory_recency_weight: float = 0.10
    memory_recency_half_life_days: float = 30.0
    memory_min_score: float = 0.20
    memory_min_relevance: float = 0.15
    memory_embedding_dimensions: int = 256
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
    default_agent: str = "assistant"
    agents: dict[str, AgentSpec] = field(
        default_factory=lambda: _load_agents({}, default_provider="qwen")
    )
    max_worker_concurrency: int = 3
    max_worker_tasks: int = 3
    worker_timeout_seconds: float = 180.0
    provider_max_concurrency: int = 4
    stream_queue_maxsize: int = 64
    approval_timeout_seconds: float = 300.0
    run_timeout_seconds: float = 300.0
    max_model_requests_per_run: int = 10
    max_tool_calls_per_run: int = 20
    max_total_tokens_per_run: int = 100_000
    max_estimated_cost_usd: float = 0.0
    providers: dict[str, ProviderConfig] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.provider_max_concurrency < 1:
            raise ValueError("provider_max_concurrency 必须大于 0")
        if self.stream_queue_maxsize < 1:
            raise ValueError("stream_queue_maxsize 必须大于 0")
        if self.approval_timeout_seconds <= 0:
            raise ValueError("approval_timeout_seconds 必须大于 0")
        if self.run_timeout_seconds <= 0:
            raise ValueError("run_timeout_seconds 必须大于 0")
        memory_weights = (
            self.memory_keyword_weight,
            self.memory_vector_weight,
            self.memory_importance_weight,
            self.memory_recency_weight,
        )
        if any(weight < 0 for weight in memory_weights) or sum(memory_weights) <= 0:
            raise ValueError("Memory 检索权重必须非负且总和大于 0")
        if self.memory_recency_half_life_days <= 0:
            raise ValueError("memory_recency_half_life_days 必须大于 0")
        if self.memory_embedding_dimensions < 32:
            raise ValueError("memory_embedding_dimensions 不能小于 32")
        if not 0 <= self.memory_min_score <= 1:
            raise ValueError("memory_min_score 必须在 0 到 1 之间")
        if not 0 <= self.memory_min_relevance <= 1:
            raise ValueError("memory_min_relevance 必须在 0 到 1 之间")
        if min(
            self.max_model_requests_per_run,
            self.max_tool_calls_per_run,
            self.max_total_tokens_per_run,
        ) < 1:
            raise ValueError("Run 请求、工具和 Token 预算必须大于 0")
        if self.max_worker_concurrency < 1 or self.max_worker_tasks < 1:
            raise ValueError("Worker 并发数和任务数必须大于 0")
        if self.worker_timeout_seconds <= 0:
            raise ValueError("worker_timeout_seconds 必须大于 0")

    def resolve_model(self, provider_name: str, model: str | None = None) -> str:
        provider_key = provider_name.lower()
        if provider_key == "fake":
            return model or "scripted-fake"
        try:
            provider = self.providers[provider_key]
        except KeyError as exc:
            supported = ", ".join(self.providers)
            raise ValueError(
                f"未知 Provider: {provider_name}；支持: {supported}"
            ) from exc
        selected = model or provider.model
        if selected not in provider.models:
            supported = ", ".join(provider.models)
            raise ValueError(
                f"Provider {provider_key} 未配置模型 {selected!r}；可用: {supported}"
            )
        return selected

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
            configured_values = configured.get(name, {})
            if not isinstance(configured_values, dict):
                raise ValueError(f"providers.{name} 必须是 TOML 表")
            merged = {**values, **configured_values}
            raw_models = configured_values.get("models", [merged["model"]])
            if not isinstance(raw_models, (list, tuple)):
                raise ValueError(f"providers.{name}.models 必须是字符串数组")
            merged["models"] = tuple(raw_models)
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
        agents = _load_agents(
            raw.get("agents", {}),
            default_provider=default_provider,
        )
        default_agent = str(raw.get("default_agent", "assistant"))
        if default_agent not in agents:
            raise ValueError(f"default_agent 不存在: {default_agent}")
        for agent in agents.values():
            if agent.provider not in providers and agent.provider != "fake":
                raise ValueError(
                    f"Agent {agent.name} 使用了未知 Provider: {agent.provider}"
                )
            if agent.model and agent.provider in providers:
                configured_models = providers[agent.provider].models
                if agent.model not in configured_models:
                    raise ValueError(
                        f"Agent {agent.name} 使用的模型 {agent.model!r} 未在 "
                        f"providers.{agent.provider}.models 中配置"
                    )

        return cls(
            default_provider=default_provider,
            max_steps=int(raw.get("max_steps", 10)),
            max_context_messages=int(raw.get("max_context_messages", 40)),
            max_context_tokens=int(raw.get("max_context_tokens", 12000)),
            summary_max_chars=int(raw.get("summary_max_chars", 4000)),
            memory_search_limit=int(raw.get("memory_search_limit", 5)),
            memory_keyword_weight=float(raw.get("memory_keyword_weight", 0.35)),
            memory_vector_weight=float(raw.get("memory_vector_weight", 0.35)),
            memory_importance_weight=float(
                raw.get("memory_importance_weight", 0.20)
            ),
            memory_recency_weight=float(raw.get("memory_recency_weight", 0.10)),
            memory_recency_half_life_days=float(
                raw.get("memory_recency_half_life_days", 30.0)
            ),
            memory_min_score=float(raw.get("memory_min_score", 0.20)),
            memory_min_relevance=float(raw.get("memory_min_relevance", 0.15)),
            memory_embedding_dimensions=int(
                raw.get("memory_embedding_dimensions", 256)
            ),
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
            default_agent=default_agent,
            agents=agents,
            max_worker_concurrency=int(raw.get("max_worker_concurrency", 3)),
            max_worker_tasks=int(raw.get("max_worker_tasks", 3)),
            worker_timeout_seconds=float(raw.get("worker_timeout_seconds", 180.0)),
            provider_max_concurrency=int(raw.get("provider_max_concurrency", 4)),
            stream_queue_maxsize=int(raw.get("stream_queue_maxsize", 64)),
            approval_timeout_seconds=float(
                raw.get("approval_timeout_seconds", 300.0)
            ),
            run_timeout_seconds=float(raw.get("run_timeout_seconds", 300.0)),
            max_model_requests_per_run=int(
                raw.get("max_model_requests_per_run", 10)
            ),
            max_tool_calls_per_run=int(raw.get("max_tool_calls_per_run", 20)),
            max_total_tokens_per_run=int(raw.get("max_total_tokens_per_run", 100_000)),
            max_estimated_cost_usd=float(raw.get("max_estimated_cost_usd", 0.0)),
            providers=providers,
        )


def _default_provider_data() -> dict[str, dict[str, Any]]:
    return {
        "qwen": {
            "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "model": "qwen3.6-plus",
            "models": ["qwen3.6-plus"],
            "api_key_env": "DASHSCOPE_API_KEY",
            "temperature": 0.7,
            "timeout": 120.0,
            "think": False,
            "max_retries": 2,
            "retry_base_seconds": 0.5,
            "retry_max_seconds": 4.0,
            "input_cost_per_million": 0.0,
            "output_cost_per_million": 0.0,
        },
        "openai": {
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o",
            "models": ["gpt-4o"],
            "api_key_env": "OPENAI_API_KEY",
            "temperature": 0.7,
            "timeout": 120.0,
            "think": False,
            "max_retries": 2,
            "retry_base_seconds": 0.5,
            "retry_max_seconds": 4.0,
            "input_cost_per_million": 0.0,
            "output_cost_per_million": 0.0,
        },
        "ollama": {
            "base_url": "http://localhost:11434",
            "model": "qwen2.5:3b",
            "models": ["qwen2.5:3b"],
            "api_key_env": None,
            "temperature": 0.7,
            "timeout": 120.0,
            "think": False,
            "max_retries": 2,
            "retry_base_seconds": 0.5,
            "retry_max_seconds": 4.0,
            "input_cost_per_million": 0.0,
            "output_cost_per_million": 0.0,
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


def _load_agents(
    raw_agents: Any,
    *,
    default_provider: str = "qwen",
) -> dict[str, AgentSpec]:
    if not isinstance(raw_agents, dict):
        raise ValueError("agents 必须是 TOML 表")
    definitions = _default_agent_data()
    for name, values in raw_agents.items():
        if not isinstance(values, dict):
            raise ValueError(f"agents.{name} 必须是 TOML 表")
        definitions[name] = {**definitions.get(name, {}), **values}
    agents: dict[str, AgentSpec] = {}
    for name, values in definitions.items():
        tools = _string_tuple(values.get("tools", ()), f"agents.{name}.tools")
        skills = _string_tuple(values.get("skills", ()), f"agents.{name}.skills")
        agent_policy = values.get("tool_policy", {})
        if not isinstance(agent_policy, dict):
            raise ValueError(f"agents.{name}.tool_policy 必须是 TOML 表")
        agents[name] = AgentSpec(
            name=name,
            description=str(values.get("description", name)),
            provider=str(values.get("provider", default_provider)),
            model=str(values["model"]) if values.get("model") else None,
            system_prompt=str(
                values.get("system_prompt", "你是一个可靠的个人 AI 助手。")
            ),
            tools=tools,
            skills=skills,
            max_steps=int(values.get("max_steps", 10)),
            memory_scope=str(values.get("memory_scope", "shared")),
            tool_policy={str(key): str(value) for key, value in agent_policy.items()},
        )
    return agents


def _string_tuple(value: Any, field_name: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(item, str) and item for item in value
    ):
        raise ValueError(f"{field_name} 必须是字符串数组")
    return tuple(value)


def _default_agent_data() -> dict[str, dict[str, Any]]:
    return {
        "assistant": {
            "description": "通用个人助手",
            "system_prompt": "你是一个可靠的个人 AI 助手。",
            "tools": [
                "calculator",
                "list_files",
                "read_file",
                "file_info",
                "search_text",
                "write_file",
            ],
            "skills": ["calculator-guide", "project-summary"],
            "max_steps": 10,
            "memory_scope": "shared",
        },
        "supervisor": {
            "description": "负责拆解任务、委派 Worker 并汇总结果",
            "system_prompt": "你是多 Agent Supervisor，负责生成有限、清晰、可验证的子任务。",
            "tools": [],
            "skills": [],
            "max_steps": 4,
            "memory_scope": "shared",
        },
        "researcher": {
            "description": "只读分析代码、文档和项目结构",
            "system_prompt": "你是只读研究员。基于文件证据分析问题，不修改任何文件。",
            "tools": ["list_files", "read_file", "file_info", "search_text"],
            "skills": ["project-summary"],
            "max_steps": 10,
            "memory_scope": "none",
        },
        "reviewer": {
            "description": "审查测试、安全边界和潜在风险",
            "system_prompt": "你是审查员。关注测试、安全、失败路径和可维护性，提供具体依据。",
            "tools": ["list_files", "read_file", "file_info", "search_text"],
            "skills": ["project-summary"],
            "max_steps": 10,
            "memory_scope": "none",
        },
    }
