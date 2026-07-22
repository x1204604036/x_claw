from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..config import ProviderConfig
from ..core.models import Message
from .openai_compatible import OpenAICompatibleProvider


class QwenProvider(OpenAICompatibleProvider):
    """阿里云百炼 DashScope OpenAI-compatible 接口。"""

    name = "qwen"

    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(config)

    def _build_payload(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> dict[str, Any]:
        payload = super()._build_payload(messages, tools)
        payload["enable_thinking"] = self.config.think
        if self.config.think:
            payload["temperature"] = 1
        return payload

