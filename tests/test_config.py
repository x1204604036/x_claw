import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from x_claw.config import AppConfig


class ConfigTest(unittest.TestCase):
    def test_qwen_is_default(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            config = AppConfig.load("a-file-that-does-not-exist.toml")

        self.assertEqual(config.default_provider, "qwen")
        self.assertEqual(config.stream_queue_maxsize, 64)
        self.assertEqual(config.max_total_tokens_per_run, 100_000)
        self.assertAlmostEqual(
            config.memory_keyword_weight + config.memory_vector_weight,
            0.70,
        )
        self.assertEqual(config.providers["qwen"].api_key_env, "DASHSCOPE_API_KEY")
        self.assertIn("dashscope.aliyuncs.com", config.providers["qwen"].base_url)
        self.assertEqual(config.providers["qwen"].models, ("qwen3.6-plus",))

    def test_environment_can_select_ollama(self) -> None:
        with patch.dict(os.environ, {"X_CLAW_PROVIDER": "ollama"}, clear=True):
            config = AppConfig.load("a-file-that-does-not-exist.toml")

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
[providers.qwen]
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
[providers.qwen]
model = "legacy-custom-model"
""",
                encoding="utf-8",
            )

            config = AppConfig.load(path)

        self.assertEqual(
            config.providers["qwen"].models,
            ("legacy-custom-model",),
        )


if __name__ == "__main__":
    unittest.main()
