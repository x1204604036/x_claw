import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from x_claw.config import AppConfig


QWEN_PROVIDER = '''
default_provider = "qwen"

[providers.qwen]
base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
model = "qwen-test"
models = ["qwen-test"]
'''


class ConfigTest(unittest.TestCase):
    def test_default_configuration_has_one_assistant(self) -> None:
        config = AppConfig()

        self.assertEqual(tuple(config.agents), ("assistant",))
        self.assertEqual(config.default_agent, "assistant")

    def test_agent_inherits_from_named_preset_and_exposes_resolution_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = root / "config.toml"
            config_path.write_text(
                f'''workspace = "{(root / "workspace").as_posix()}"
{QWEN_PROVIDER}

[agent_presets.readonly]
provider = "qwen"
system_prompt = "只读分析"
tools = ["read_file", "search_text"]
skills = ["project-summary"]
memory_scope = "none"
max_steps = 6

[agents.code_reader]
preset = "readonly"
description = "代码阅读 Agent"
max_steps = 3
''',
                encoding="utf-8",
            )

            agent = AppConfig.load(config_path).agents["code_reader"]
            snapshot = agent.resolution_snapshot()

            self.assertEqual(agent.system_prompt, "只读分析")
            self.assertEqual(agent.tools, ("read_file", "search_text"))
            self.assertEqual(agent.max_steps, 3)
            self.assertEqual(agent.inherits_from, ("preset:readonly",))
            self.assertEqual(snapshot["name"], "code_reader")
            self.assertEqual(snapshot["inherits_from"], ["preset:readonly"])

    def test_agent_inheritance_cycle_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = root / "config.toml"
            config_path.write_text(
                f'''workspace = "{(root / "workspace").as_posix()}"
{QWEN_PROVIDER}

[agent_presets.a]
extends = "b"

[agent_presets.b]
extends = "a"

[agents.cyclic]
preset = "a"
''',
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "继承循环"):
                AppConfig.load(config_path)

    def test_missing_config_file_is_rejected(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "配置文件不存在"):
                AppConfig.load("a-file-that-does-not-exist.toml")

    def test_only_toml_declared_providers_are_loaded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.toml"
            path.write_text(
                '''default_provider = "ollama"

[providers.ollama]
base_url = "http://localhost:11434"
model = "qwen3.5:4b"
models = ["qwen3.5:4b"]
''',
                encoding="utf-8",
            )

            config = AppConfig.load(path)

        self.assertEqual(tuple(config.providers), ("ollama",))
        self.assertEqual(config.providers["ollama"].model, "qwen3.5:4b")

    def test_environment_can_select_ollama(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.toml"
            path.write_text(
                '''default_provider = "qwen"

[providers.qwen]
base_url = "https://example.test/v1"
model = "qwen-test"

[providers.ollama]
base_url = "http://localhost:11434"
model = "local-test"
''',
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"X_CLAW_PROVIDER": "ollama"}, clear=True):
                config = AppConfig.load(path)

        self.assertEqual(config.default_provider, "ollama")
        self.assertTrue(
            all(agent.provider == "ollama" for agent in config.agents.values())
        )

    def test_explicit_agent_provider_overrides_default_provider(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.toml"
            path.write_text(
                """
default_provider = "ollama"

[providers.ollama]
base_url = "http://localhost:11434"
model = "local-test"

[providers.qwen]
base_url = "https://example.test/v1"
model = "qwen-test"

[agents.assistant]
provider = "qwen"
""",
                encoding="utf-8",
            )

            config = AppConfig.load(path)

        self.assertEqual(config.agents["assistant"].provider, "qwen")
        self.assertEqual(config.agents["supervisor"].provider, "ollama")

    def test_stream_queue_must_be_positive(self) -> None:
        with self.assertRaisesRegex(ValueError, "stream_queue_maxsize"):
            AppConfig(stream_queue_maxsize=0)

    def test_provider_output_reserve_must_fit_context_window(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.toml"
            path.write_text(
                """
default_provider = "ollama"

[providers.ollama]
base_url = "http://localhost:11434"
model = "local-test"
context_window = 4096
max_output_tokens = 4096
""",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "max_output_tokens"):
                AppConfig.load(path)

    def test_memory_weights_must_have_positive_total(self) -> None:
        with self.assertRaisesRegex(ValueError, "Memory 检索权重"):
            AppConfig(
                memory_keyword_weight=0,
                memory_vector_weight=0,
                memory_importance_weight=0,
                memory_recency_weight=0,
            )

    def test_provider_can_declare_switchable_models(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.toml"
            path.write_text(
                """
default_provider = "qwen"

[providers.qwen]
base_url = "https://example.test/v1"
model = "qwen-primary"
models = ["qwen-primary", "qwen-fast"]
""",
                encoding="utf-8",
            )

            config = AppConfig.load(path)

        self.assertEqual(
            config.providers["qwen"].models,
            ("qwen-primary", "qwen-fast"),
        )
        self.assertEqual(config.resolve_model("qwen", "qwen-fast"), "qwen-fast")
        with self.assertRaisesRegex(ValueError, "未配置模型"):
            config.resolve_model("qwen", "qwen-unknown")

    def test_legacy_model_override_becomes_the_only_configured_model(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.toml"
            path.write_text(
                """
default_provider = "qwen"

[providers.qwen]
base_url = "https://example.test/v1"
model = "legacy-custom-model"
""",
                encoding="utf-8",
            )

            config = AppConfig.load(path)

        self.assertEqual(
            config.providers["qwen"].models,
            ("legacy-custom-model",),
        )

    def test_web_config_loads_tavily_without_storing_a_key(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.toml"
            path.write_text(
                """
default_provider = "qwen"

[providers.qwen]
base_url = "https://example.test/v1"
model = "qwen-test"

[web]
enabled = true
provider = "tavily"
api_key_env = "CUSTOM_TAVILY_KEY"
search_depth = "basic"
max_results = 8
fetch_max_chars = 16000
""",
                encoding="utf-8",
            )

            config = AppConfig.load(path)

        self.assertTrue(config.web.enabled)
        self.assertEqual(config.web.provider, "tavily")
        self.assertEqual(config.web.api_key_env, "CUSTOM_TAVILY_KEY")
        self.assertEqual(config.web.search_depth, "basic")
        self.assertEqual(config.web.max_results, 8)
        self.assertEqual(config.web.fetch_max_chars, 16000)

    def test_web_config_rejects_unsupported_search_depth(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.toml"
            path.write_text(
                """
default_provider = "qwen"

[providers.qwen]
base_url = "https://example.test/v1"
model = "qwen-test"

[web]
search_depth = "unbounded"
""",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "search_depth"):
                AppConfig.load(path)

    def test_default_agents_can_use_web_tools_and_research_skill(self) -> None:
        config = AppConfig.load(Path(__file__).parents[1] / "config.example.toml")

        self.assertEqual(config.tool_policy["web_search"], "allow")
        self.assertEqual(config.tool_policy["web_fetch"], "allow")
        for name in ("assistant", "researcher"):
            self.assertIn("web_search", config.agents[name].tools)
            self.assertIn("web_fetch", config.agents[name].tools)
            self.assertIn("web-research", config.agents[name].skills)


if __name__ == "__main__":
    unittest.main()
