from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Sequence
from typing import Any

from ..config import ProviderConfig
from ..core.models import Message, ModelResponse, ModelStreamEvent, ToolCall, Usage
from .http import post_json, stream_json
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

    async def stream(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> AsyncIterator[ModelStreamEvent]:
        payload = self._build_payload(messages, tools)
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
        content_parts: list[str] = []
        raw_tool_calls: dict[int, dict[str, str]] = {}
        usage = Usage()
        finish_reason: str | None = None

        async for data in stream_json(
            f"{self.config.base_url.rstrip('/')}/chat/completions",
            payload,
            headers={"Authorization": f"Bearer {self._api_key()}"},
            timeout=self.config.timeout,
        ):
            raw_usage = data.get("usage") or {}
            if raw_usage:
                usage = Usage(
                    input_tokens=int(raw_usage.get("prompt_tokens", 0)),
                    output_tokens=int(raw_usage.get("completion_tokens", 0)),
                )
            choices = data.get("choices") or []
            if not choices:
                continue
            choice = choices[0]
            finish_reason = choice.get("finish_reason") or finish_reason
            delta = choice.get("delta") or {}
            content = delta.get("content") or ""
            if content:
                content_parts.append(content)
                yield ModelStreamEvent(delta=content)
            for raw_call in delta.get("tool_calls", []) or []:
                index = int(raw_call.get("index", len(raw_tool_calls)))
                accumulated = raw_tool_calls.setdefault(
                    index,
                    {"id": "", "name": "", "arguments": ""},
                )
                accumulated["id"] += raw_call.get("id") or ""
                function = raw_call.get("function") or {}
                accumulated["name"] += function.get("name") or ""
                arguments = function.get("arguments")
                if isinstance(arguments, str):
                    accumulated["arguments"] += arguments

        tool_calls = [
            ToolCall(
                id=item["id"],
                name=item["name"],
                arguments=self._parse_stream_arguments(item["arguments"]),
            )
            for _, item in sorted(raw_tool_calls.items())
        ]
        response = ModelResponse(
            message=Message(
                role="assistant",
                content="".join(content_parts),
                tool_calls=tool_calls,
            ),
            usage=usage,
            finish_reason=finish_reason,
        )
        yield ModelStreamEvent(response=response)

    @staticmethod
    def _parse_stream_arguments(arguments: str) -> dict[str, Any]:
        if not arguments:
            return {}
        try:
            parsed = json.loads(arguments)
        except json.JSONDecodeError as exc:
            raise ProviderResponseError("模型返回了非法工具参数 JSON") from exc
        if not isinstance(parsed, dict):
            raise ProviderResponseError("模型工具参数必须是 JSON 对象")
        return parsed

    def _build_payload(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [self._serialize_message(message) for message in messages],
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_output_tokens,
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
