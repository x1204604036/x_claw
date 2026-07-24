import os
import unittest
from unittest.mock import patch

from x_claw.config import AppConfig


class ConfigTest(unittest.TestCase):
    def test_qwen_is_default(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            config = AppConfig.load("a-file-that-does-not-exist.toml")

        self.assertEqual(config.default_provider, "qwen")
        self.assertEqual(config.stream_queue_maxsize, 64)
        self.assertEqual(config.max_total_tokens_per_run, 100_000)
        self.assertEqual(config.providers["qwen"].api_key_env, "DASHSCOPE_API_KEY")
        self.assertIn("dashscope.aliyuncs.com", config.providers["qwen"].base_url)

    def test_environment_can_select_ollama(self) -> None:
        with patch.dict(os.environ, {"X_CLAW_PROVIDER": "ollama"}, clear=True):
            config = AppConfig.load("a-file-that-does-not-exist.toml")

        self.assertEqual(config.default_provider, "ollama")

    def test_stream_queue_must_be_positive(self) -> None:
        with self.assertRaisesRegex(ValueError, "stream_queue_maxsize"):
            AppConfig(stream_queue_maxsize=0)


if __name__ == "__main__":
    unittest.main()
