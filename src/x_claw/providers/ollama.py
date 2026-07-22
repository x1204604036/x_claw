from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from ..config import ProviderConfig
from ..core.models import Message, ModelResponse, ToolCall, Usage
from .http import post_json


class OllamaProvider:
    name = "ollama"

    def __init__(self, config: ProviderConfig) -> None:
        self.config = config
        self.model = config.model

    async def generate(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> ModelResponse:
        data = await post_json(
            f"{self.config.base_url.rstrip('/')}/api/chat",
            self._build_payload(messages, tools),
            timeout=self.config.timeout,
        )
        return self._parse_response(data)

    def _build_payload(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> dict[str, Any]:
        serialized = []
        for message in messages:
            item: dict[str, Any] = {
                "role": message.role,
                "content": message.content or "",
            }
            if message.tool_calls:
                item["tool_calls"] = [
                    {
                        "function": {
                            "name": call.name,
                            "arguments": call.arguments,
                        }
                    }
                    for call in message.tool_calls
                ]
            serialized.append(item)
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": serialized,
            "stream": False,
            "options": {"temperature": self.config.temperature},
        }
        if self.config.think:
            payload["think"] = True
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool["name"],
                        "description": tool.get("description", ""),
                        "parameters": tool.get("input_schema", {}),
                    },
                }
                for tool in tools
            ]
        return payload

    def _parse_response(self, data: dict[str, Any]) -> ModelResponse:
        raw_message = data.get("message", {})
        calls = []
        for raw_call in raw_message.get("tool_calls", []) or []:
            function = raw_call.get("function", {})
            calls.append(
                ToolCall(
                    id=raw_call.get("id") or f"ollama-{uuid.uuid4().hex}",
                    name=function.get("name", ""),
                    arguments=function.get("arguments", {}) or {},
                )
            )
        return ModelResponse(
            message=Message(
                role="assistant",
                content=raw_message.get("content") or "",
                tool_calls=calls,
            ),
            usage=Usage(
                input_tokens=int(data.get("prompt_eval_count", 0)),
                output_tokens=int(data.get("eval_count", 0)),
            ),
            finish_reason="stop" if data.get("done") else None,
        )

