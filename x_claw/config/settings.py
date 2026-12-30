"""Load application settings from TOML, then apply environment overrides."""
from dataclasses import dataclass, field
from pathlib import Path
import os
import math
import tomllib


DEFAULT_CONFIG = Path(__file__).with_name("default.toml")


@dataclass(frozen=True)
class ModelConfig:
    model: str
    base_url: str
    api_key: str = ""
    context_window_tokens: int = 8192
    max_output_tokens: int = 1024
    input_cost_per_million: float | None = None
    output_cost_per_million: float | None = None
    tokenizer_path: str | None = None


@dataclass(frozen=True)
class EmbeddingConfig:
    model: str
    base_url: str
    api_key: str = ""
    timeout_seconds: float = 10
    query_timeout_seconds: float = 3
    min_similarity: float = 0.45


@dataclass(frozen=True)
class SearchConfig:
    enabled: bool = False
    api_key: str = field(default="", repr=False)
    timeout_seconds: float = 15
    max_results: int = 5
    search_depth: str = "basic"


@dataclass(frozen=True)
class ReflectionConfig:
    """Deterministic guard against repeated or unhelpful search calls.

    No extra model calls: when search results repeat or fail to answer, a short
    reflection hint is appended to the conversation so the same ReAct loop can
    change strategy instead of spinning until max_steps.
    """
    enabled: bool = True
    max_stale_rounds: int = 2
    max_hints: int = 2
    similarity_threshold: float = 0.72


@dataclass(frozen=True)
class TaskConfig:
    enabled: bool = True
    max_search_calls: int = 6
    max_stale_rounds: int = 2
    max_replans: int = 1


@dataclass(frozen=True)
class KnowledgeConfig:
    enabled: bool = False
    max_fetch_bytes: int = 2_000_000
    max_document_chars: int = 120_000
    max_documents: int = 200
    max_chunks: int = 5000
    max_pending: int = 20
    fetch_timeout_seconds: float = 20
    index_timeout_seconds: float = 60


@dataclass(frozen=True)
class Settings:
    models: dict[str, ModelConfig]
    default_model: str
    tool_root: Path
    log_file: Path
    model_io_log_file: Path
    request_flow_log_file: Path
    max_steps: int
    agent_timeout_seconds: float
    database: Path
    active_timeout_hours: float
    retention_days: int
    request_timeout_seconds: float
    recent_turns: int
    max_recalled_turns: int
    min_relevance: float
    summary_timeout_seconds: float
    max_tool_result_bytes: int
    memory_extract_timeout_seconds: float = 15
    memory_learning_enabled: bool = True
    embeddings: dict[str, EmbeddingConfig] = field(default_factory=dict)
    default_embedding: str | None = None
    skills_enabled: bool = True
    skill_budget_ratio: float = 0.25
    skill_learning_enabled: bool = True
    skill_min_experiences: int = 3
    skill_timeout_seconds: float = 30
    skill_experience_retention_days: int = 30
    search: SearchConfig = field(default_factory=SearchConfig)
    reflection: ReflectionConfig = field(default_factory=ReflectionConfig)
    task: TaskConfig = field(default_factory=TaskConfig)
    persona_dir: Path | None = None
    persona_enabled: bool = True
    persona_learning_enabled: bool = True
    persona_budget_ratio: float = 0.25
    persona_timeout_seconds: float = 15
    tool_policy: list[dict[str, str]] = field(default_factory=list)
    max_run_tokens: int = 0
    max_run_model_calls: int = 0
    max_run_cost: float = 0
    max_daily_cost: float = 0
    cost_currency: str = 'USD'
    max_concurrent_requests: int = 8
    knowledge: KnowledgeConfig = field(default_factory=KnowledgeConfig)

    @property
    def persona_root(self) -> Path:
        return (self.persona_dir or self.database.parent / 'persona').resolve()

    @property
    def embedding(self) -> EmbeddingConfig | None:
        return self.embeddings[self.default_embedding] if self.default_embedding else None

    @classmethod
    def load(cls, path: str | Path | None = None, environ: dict[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        config_path = Path(path or env.get("X_CLAW_CONFIG") or DEFAULT_CONFIG).expanduser().resolve()
        with config_path.open("rb") as stream:
            data = tomllib.load(stream)
        app = data["app"]
        def price(prefix, definition, name):
            value = env.get(f'{prefix}_{name.upper()}') or definition.get(name)
            return float(value) if value is not None else None
        models = {}
        for name, definition in data["models"].items():
            prefix = name.upper()
            key_env = definition.get("api_key_env")
            models[name] = ModelConfig(
                model=env.get(f"{prefix}_MODEL", definition["model"]),
                base_url=env.get(f"{prefix}_BASE_URL", definition["base_url"]),
                api_key=env.get(key_env, "") if key_env else definition.get("api_key", ""),
                context_window_tokens=int(env.get(f"{prefix}_CONTEXT_WINDOW_TOKENS", definition.get("context_window_tokens", 8192))),
                max_output_tokens=int(env.get(f"{prefix}_MAX_OUTPUT_TOKENS", definition.get("max_output_tokens", 1024))),
                tokenizer_path=env.get(f"{prefix}_TOKENIZER_PATH", definition.get("tokenizer_path")) or None,
                input_cost_per_million=price(prefix, definition, 'input_cost_per_million'),
                output_cost_per_million=price(prefix, definition, 'output_cost_per_million'),
            )
        legacy_embedding = "embedding" in data and "embeddings" not in data
        embedding_definitions = data.get("embeddings", {"default": data["embedding"]} if legacy_embedding else {})
        embeddings = {}
        for name, definition in embedding_definitions.items():
            prefix = "EMBEDDING" if legacy_embedding else f"{name.upper()}_EMBEDDING"
            key_env = definition.get("api_key_env")
            embeddings[name] = EmbeddingConfig(
                model=env.get(f"{prefix}_MODEL", definition["model"]),
                base_url=env.get(f"{prefix}_BASE_URL", definition["base_url"]),
                api_key=env.get(f"{prefix}_API_KEY", env.get(key_env, "") if key_env else definition.get("api_key", "")),
                timeout_seconds=float(env.get(f"{prefix}_TIMEOUT_SECONDS", definition.get("timeout_seconds", 10))),
                query_timeout_seconds=float(env.get(f"{prefix}_QUERY_TIMEOUT_SECONDS", definition.get("query_timeout_seconds", 3))),
                min_similarity=float(env.get(f"{prefix}_MIN_SIMILARITY", definition.get("min_similarity", 0.45))),
            )
        selected_embedding = env.get("DEFAULT_EMBEDDING", app.get("default_embedding", "default" if legacy_embedding else "none"))
        skill_config = data.get("skills", {})
        search_config = data.get("search", {})
        reflection_config = data.get("reflection", {})
        persona_config = data.get('persona', {})
        search_enabled = str(env.get("SEARCH_ENABLED", search_config.get("enabled", False))).lower()
        if search_enabled not in {"true", "false", "1", "0"}:
            raise ValueError("SEARCH_ENABLED must be true or false")
        def enabled(key, config_key, default=True, section=None):
            value = str(env.get(key, (skill_config if section is None else section).get(config_key, default))).lower()
            if value not in {"true", "false", "1", "0"}:
                raise ValueError(f"{key} must be true or false")
            return value in {"true", "1"}
        task_config = data.get('task', {})
        knowledge_config = data.get('knowledge', {})
        settings = cls(
            knowledge=KnowledgeConfig(
                enabled=enabled('KNOWLEDGE_ENABLED', 'enabled', default=False, section=knowledge_config),
                **{key: cast(env.get('KNOWLEDGE_'+key.upper(), knowledge_config.get(key, default)))
                   for key, cast, default in (
                       ('max_fetch_bytes', int, 2_000_000), ('max_document_chars', int, 120_000),
                       ('max_documents', int, 200), ('max_chunks', int, 5000), ('max_pending', int, 20),
                       ('fetch_timeout_seconds', float, 20), ('index_timeout_seconds', float, 60))}),
            task=TaskConfig(
                enabled=enabled('TASK_ENABLED', 'enabled', section=task_config),
                max_search_calls=int(env.get('TASK_MAX_SEARCH_CALLS', task_config.get('max_search_calls', 6))),
                max_stale_rounds=int(env.get('TASK_MAX_STALE_ROUNDS', task_config.get('max_stale_rounds', 2))),
                max_replans=int(env.get('TASK_MAX_REPLANS', task_config.get('max_replans', 1))),
            ),
            memory_learning_enabled=enabled('MEMORY_LEARNING_ENABLED', 'learning_enabled', section=data.get('memory', {})),
            max_run_tokens=int(env.get('MAX_RUN_TOKENS', data.get('budgets', {}).get('max_run_tokens', 0))),
            max_run_model_calls=int(env.get('MAX_RUN_MODEL_CALLS', data.get('budgets', {}).get('max_run_model_calls', 0))),
            max_run_cost=float(env.get('MAX_RUN_COST', data.get('budgets', {}).get('max_run_cost', 0))),
            max_daily_cost=float(env.get('MAX_DAILY_COST', data.get('budgets', {}).get('max_daily_cost', 0))),
            cost_currency=data.get('budgets', {}).get('currency', 'USD'),
            max_concurrent_requests=int(env.get('MAX_CONCURRENT_REQUESTS', app.get('max_concurrent_requests', 8))),
            tool_policy=data.get('tools', {}).get('policy', []),
            persona_dir=Path(env.get('PERSONA_DIR', persona_config.get('root'))).expanduser() if env.get('PERSONA_DIR', persona_config.get('root')) else None,
            persona_enabled=enabled('PERSONA_ENABLED', 'enabled', section=persona_config),
            persona_learning_enabled=enabled('PERSONA_LEARNING_ENABLED', 'learning_enabled', section=persona_config),
            persona_budget_ratio=float(env.get('PERSONA_BUDGET_RATIO', persona_config.get('budget_ratio', 0.25))),
            persona_timeout_seconds=float(env.get('PERSONA_TIMEOUT_SECONDS', persona_config.get('timeout_seconds', 15))),
            search=SearchConfig(
                enabled=search_enabled in {"true", "1"},
                api_key=env.get(search_config.get("api_key_env", "TAVILY_API_KEY"), ""),
                timeout_seconds=float(env.get("SEARCH_TIMEOUT_SECONDS", search_config.get("timeout_seconds", 15))),
                max_results=int(env.get("SEARCH_MAX_RESULTS", search_config.get("max_results", 5))),
                search_depth=env.get("SEARCH_DEPTH", search_config.get("search_depth", "basic")),
            ),
            reflection=ReflectionConfig(
                enabled=enabled("REFLECTION_ENABLED", "enabled", default=True, section=reflection_config),
                max_stale_rounds=int(env.get("REFLECTION_MAX_STALE_ROUNDS", reflection_config.get("max_stale_rounds", 2))),
                max_hints=int(env.get("REFLECTION_MAX_HINTS", reflection_config.get("max_hints", 2))),
                similarity_threshold=float(env.get("REFLECTION_SIMILARITY_THRESHOLD", reflection_config.get("similarity_threshold", 0.72))),
            ),
            models=models,
            default_model=env.get("DEFAULT_MODEL", app["default_model"]),
            tool_root=Path(env.get("TOOL_ROOT", data["tools"]["root"])).expanduser(),
            log_file=Path(env.get("LOG_FILE", data["logging"]["file"])).expanduser(),
            model_io_log_file=Path(env.get("MODEL_IO_LOG_FILE", data["logging"]["model_io_file"])).expanduser(),
            request_flow_log_file=Path(env.get("REQUEST_FLOW_LOG_FILE", data["logging"].get("request_flow_file", "./logs/request_flow.log"))).expanduser(),
            max_steps=int(env.get("MAX_STEPS", app["max_steps"])),
            agent_timeout_seconds=float(env.get("AGENT_TIMEOUT_SECONDS", app["agent_timeout_seconds"])),
            database=Path(env.get("SESSION_DATABASE", data["session"]["database"])).expanduser(),
            active_timeout_hours=float(env.get("ACTIVE_TIMEOUT_HOURS", data["session"]["active_timeout_hours"])),
            retention_days=int(env.get("RETENTION_DAYS", data["session"]["retention_days"])),
            request_timeout_seconds=float(env.get("REQUEST_TIMEOUT_SECONDS", data["session"]["request_timeout_seconds"])),
            recent_turns=int(env.get("RECENT_TURNS", data["context"]["recent_turns"])),
            max_recalled_turns=int(env.get("MAX_RECALLED_TURNS", data["context"]["max_recalled_turns"])),
            min_relevance=float(env.get("MIN_RELEVANCE", data["context"]["min_relevance"])),
            summary_timeout_seconds=float(env.get("SUMMARY_TIMEOUT_SECONDS", data["context"]["summary_timeout_seconds"])),
            max_tool_result_bytes=int(env.get("MAX_TOOL_RESULT_BYTES", data["context"]["max_tool_result_bytes"])),
            memory_extract_timeout_seconds=float(env.get("MEMORY_EXTRACT_TIMEOUT_SECONDS", data.get("memory", {}).get("extract_timeout_seconds", 15))),
            embeddings=embeddings,
            default_embedding=selected_embedding if selected_embedding and selected_embedding.lower() != "none" else None,
            skills_enabled=enabled("SKILLS_ENABLED", "enabled"),
            skill_budget_ratio=float(env.get("SKILL_BUDGET_RATIO", skill_config.get("budget_ratio", 0.25))),
            skill_learning_enabled=enabled("SKILL_LEARNING_ENABLED", "learning_enabled"),
            skill_min_experiences=int(env.get("SKILL_MIN_EXPERIENCES", skill_config.get("min_experiences", 3))),
            skill_timeout_seconds=float(env.get("SKILL_TIMEOUT_SECONDS", skill_config.get("timeout_seconds", 30))),
            skill_experience_retention_days=int(env.get("SKILL_EXPERIENCE_RETENTION_DAYS", skill_config.get("experience_retention_days", 30))),
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        limits = (self.knowledge.max_fetch_bytes, self.knowledge.max_document_chars, self.knowledge.max_documents,
                  self.knowledge.max_chunks, self.knowledge.max_pending)
        if any(type(n) is not int or n < 1 for n in limits) or any(
            not math.isfinite(n) or n <= 0 for n in (self.knowledge.fetch_timeout_seconds, self.knowledge.index_timeout_seconds)
        ):
            raise ValueError('Knowledge limits and timeouts must be positive and finite')
        if any(type(n) is not int or n < 0 for n in (self.max_run_tokens, self.max_run_model_calls)) or self.max_concurrent_requests < 1:
            raise ValueError('Invalid model or concurrency limits')
        if any(not math.isfinite(n) or n < 0 for n in (self.max_run_cost, self.max_daily_cost)) or not self.cost_currency:
            raise ValueError('Invalid cost budget or currency')
        for model in self.models.values():
            prices = (model.input_cost_per_million, model.output_cost_per_million)
            if any(p is not None and (not math.isfinite(p) or p < 0) for p in prices):
                raise ValueError('Model prices must be finite and nonnegative')
            if (self.max_run_cost or self.max_daily_cost) and model.api_key and any(p is None for p in prices):
                raise ValueError('Cost budgets require explicit input/output prices for every enabled model')
        if not isinstance(self.tool_policy, list) or any(
            not isinstance(rule, dict) or set(rule) - {'tool', 'path', 'action'} or
            not isinstance(rule.get('tool'), str) or not rule['tool'] or
            rule.get('action') not in {'allow', 'deny', 'approve'} or
            ('path' in rule and (not isinstance(rule['path'], str) or not rule['path']))
            for rule in self.tool_policy
        ):
            raise ValueError('Invalid tool policy: tool, optional path and allow|deny|approve action required')
        if not math.isfinite(self.persona_budget_ratio) or not 0 < self.persona_budget_ratio <= 0.3 or not math.isfinite(self.persona_timeout_seconds) or self.persona_timeout_seconds <= 0:
            raise ValueError('Invalid persona budget or timeout')
        if self.persona_enabled and (self.tool_root.resolve().is_relative_to(self.persona_root) or self.persona_root.is_relative_to((self.tool_root / 'skills').resolve())):
            raise ValueError('Persona directory must not contain TOOL_ROOT or be inside its skills directory')
        if self.search.enabled and not self.search.api_key.strip():
            raise ValueError("Search is enabled but Tavily API key missing")
        if (not math.isfinite(self.search.timeout_seconds) or self.search.timeout_seconds <= 0
                or not 1 <= self.search.max_results <= 20
                or self.search.search_depth not in {"basic", "advanced"}):
            raise ValueError("Invalid search settings: positive finite timeout, max_results 1..20, depth basic|advanced")
        if self.search.enabled and self.max_tool_result_bytes < 1024:
            raise ValueError("Search requires MAX_TOOL_RESULT_BYTES >= 1024")
        if self.task.max_search_calls < 1 or self.task.max_stale_rounds < 1 or self.task.max_replans < 0:
            raise ValueError('Invalid task settings: positive search/stale limits and nonnegative replans')
        if (self.reflection.max_stale_rounds < 1 or self.reflection.max_hints < 1
                or not 0 < self.reflection.similarity_threshold <= 1
                or not math.isfinite(self.reflection.similarity_threshold)):
            raise ValueError("Invalid reflection settings: stale rounds and hints >= 1, threshold in (0, 1]")
        if self.skill_min_experiences < 3 or self.skill_timeout_seconds <= 0 or self.skill_experience_retention_days < 1:
            raise ValueError("Invalid skill learning settings: minimum experiences >= 3, timeout and retention > 0")
        if not 0 < self.skill_budget_ratio <= 0.3:
            raise ValueError("Skill catalog budget ratio must be in (0, 0.3]")
        if self.max_steps < 1 or self.agent_timeout_seconds <= 0:
            raise ValueError("MAX_STEPS and AGENT_TIMEOUT_SECONDS must be positive")
        if not self.models or self.default_model not in self.models:
            raise ValueError("DEFAULT_MODEL must name a configured model")
        log_paths = {self.log_file.resolve(), self.model_io_log_file.resolve(), self.request_flow_log_file.resolve()}
        if len(log_paths) != 3:
            raise ValueError("Application, model I/O, and request flow logs must use different files")
        if not self.models[self.default_model].api_key:
            raise ValueError("Default model is unavailable: API key missing")
        for name, model in self.models.items():
            if not model.model or not model.base_url:
                raise ValueError(f"Model {name} needs model and base_url")
            if model.context_window_tokens <= model.max_output_tokens or model.max_output_tokens < 1:
                raise ValueError(f"Invalid context budget for model {name}")
        if min(self.active_timeout_hours, self.retention_days, self.request_timeout_seconds, self.recent_turns, self.max_recalled_turns, self.summary_timeout_seconds, self.max_tool_result_bytes) <= 0 or not 0 <= self.min_relevance <= 1:
            raise ValueError("Invalid session or context settings")
        if self.max_tool_result_bytes < 64:
            raise ValueError("MAX_TOOL_RESULT_BYTES must be at least 64")
        if self.memory_extract_timeout_seconds <= 0:
            raise ValueError("MEMORY_EXTRACT_TIMEOUT_SECONDS must be positive")
        if self.default_embedding and self.default_embedding not in self.embeddings:
            raise ValueError("DEFAULT_EMBEDDING must name a configured embedding model or none")
        if self.embedding and not self.embedding.api_key:
            raise ValueError("Default embedding model is unavailable: API key missing")
        for name, embedding in self.embeddings.items():
            if not embedding.model or not embedding.base_url or embedding.timeout_seconds <= 0 or embedding.query_timeout_seconds <= 0 or not 0 <= embedding.min_similarity <= 1:
                raise ValueError(f"Invalid embedding settings for {name}")
