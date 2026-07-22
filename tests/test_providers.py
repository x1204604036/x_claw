import unittest

from x_claw.config import ProviderConfig
from x_claw.core.models import Message
from x_claw.providers.ollama import OllamaProvider
from x_claw.providers.qwen import QwenProvider


class ProviderContractTest(unittest.TestCase):
    def test_qwen_uses_openai_tool_schema_and_thinking_flag(self) -> None:
        provider = QwenProvider(
            ProviderConfig(
                name="qwen",
                base_url="https://example.test/v1",
                model="qwen-test",
                api_key_env="DASHSCOPE_API_KEY",
            )
        )
        payload = provider._build_payload(
            [Message(role="user", content="2+2")],
            [
                {
                    "name": "calculator",
                    "description": "calculate",
                    "input_schema": {"type": "object"},
                }
            ],
        )

        self.assertEqual(payload["model"], "qwen-test")
        self.assertFalse(payload["enable_thinking"])
        self.assertEqual(payload["tools"][0]["function"]["name"], "calculator")

    def test_ollama_parses_native_response(self) -> None:
        provider = OllamaProvider(
            ProviderConfig(
                name="ollama",
                base_url="http://localhost:11434",
                model="qwen2.5:3b",
            )
        )
        response = provider._parse_response(
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "calculator",
                                "arguments": {"expression": "2+2"},
                            }
                        }
                    ],
                },
                "done": True,
            }
        )

        self.assertEqual(response.message.tool_calls[0].name, "calculator")


if __name__ == "__main__":
    unittest.main()

