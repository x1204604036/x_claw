from __future__ import annotations

import json
import os
from collections.abc import Sequence
from typing import Any

from ..config import ProviderConfig
from ..core.models import Message, ModelResponse, ToolCall, Usage
from .http import post_json
from .errors import ProviderAuthenticationError, ProviderResponseError


class OpenAICompatibleProvider:
    name = "openai"

    def __init__(self, config: ProviderConfig) -> None:
        self.config = config
        self.model = config.model

    def _api_key(self) -> str:
        env_name = self.config.api_key_env or "OPENAI_API_KEY"
        value = os.getenv(env_name)
        if not value:
            raise ProviderAuthenticationError(
                f"缺少 API Key，请设置环境变量 {env_name}"
            )
        return value

    async def generate(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> ModelResponse:
        data = await post_json(
            f"{self.config.base_url.rstrip('/')}/chat/completions",
            self._build_payload(messages, tools),
            headers={"Authorization": f"Bearer {self._api_key()}"},
            timeout=self.config.timeout,
        )
        return self._parse_response(data)

    def _build_payload(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [self._serialize_message(message) for message in messages],
            "temperature": self.config.temperature,
            "stream": False,
        }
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
            payload["tool_choice"] = "auto"
        return payload

    def _serialize_message(self, message: Message) -> dict[str, Any]:
        item: dict[str, Any] = {"role": message.role, "content": message.content}
        if message.tool_call_id:
            item["tool_call_id"] = message.tool_call_id
        if message.name:
            item["name"] = message.name
        if message.tool_calls:
            item["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(call.arguments, ensure_ascii=False),
                    },
                }
                for call in message.tool_calls
            ]
        return item

    def _parse_response(self, data: dict[str, Any]) -> ModelResponse:
        if not isinstance(data.get("choices"), list) or not data["choices"]:
            raise ProviderResponseError("模型响应缺少 choices")
        choice = data.get("choices", [{}])[0]
        raw_message = choice.get("message", {})
        tool_calls: list[ToolCall] = []
        for raw_call in raw_message.get("tool_calls", []) or []:
            function = raw_call.get("function", {})
            arguments = function.get("arguments", {})
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except json.JSONDecodeError as exc:
                    raise ProviderResponseError(
                        "模型返回了非法工具参数 JSON"
                    ) from exc
            tool_calls.append(
                ToolCall(
                    id=raw_call.get("id", ""),
                    name=function.get("name", ""),
                    arguments=arguments,
                )
            )
        usage = data.get("usage", {})
        return ModelResponse(
            message=Message(
                role="assistant",
                content=raw_message.get("content") or "",
                tool_calls=tool_calls,
            ),
            usage=Usage(
                input_tokens=int(usage.get("prompt_tokens", 0)),
                output_tokens=int(usage.get("completion_tokens", 0)),
            ),
            finish_reason=choice.get("finish_reason"),
        )
