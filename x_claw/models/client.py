"""OpenAI-compatible model registration and calls."""
from dataclasses import dataclass
from typing import Any
import json
import logging
import uuid
import httpx

from x_claw.config.settings import Settings
from x_claw.logging.setup import setup_model_io_logging, close_model_io_logging
from x_claw.observability.tracing import run_context, safe_data, safe_text
from x_claw.context import tokens


model_io_logger = logging.getLogger("x_claw.model_io")


class ModelReply(dict):
    """Assistant message with out-of-band provider metadata."""
    def __init__(self, message, metadata):
        super().__init__(message)
        self.metadata = metadata


@dataclass(frozen=True)
class ModelSpec:
    name: str
    model: str
    base_url: str
    api_key: str
    max_output_tokens: int


class ModelRegistry:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self._client = client or httpx.AsyncClient(timeout=60)
        self._owns_client = client is None
        self._model_io_log_file = settings.model_io_log_file
        self.accounting = None
        self._configs = settings.models
        setup_model_io_logging()
        self._models = {
            name: ModelSpec(name, model.model, model.base_url, model.api_key, model.max_output_tokens)
            for name, model in settings.models.items() if model.api_key
        }

    def available(self) -> list[dict[str, str]]:
        return [{"name": spec.name, "model": spec.model} for spec in self._models.values()]

    def get(self, name: str) -> ModelSpec:
        try:
            return self._models[name]
        except KeyError as exc:
            raise ValueError(f"Model unavailable: {name}") from exc

    async def chat(self, name: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
                   *, response_format: dict[str, Any] | None = None, reasoning_effort: str | None = None) -> dict[str, Any]:
        spec = self.get(name)
        payload: dict[str, Any] = {"model": spec.model, "messages": messages, "stream": False, "max_tokens": spec.max_output_tokens}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if response_format is not None:
            payload["response_format"] = response_format
        if reasoning_effort is not None:
            payload["reasoning_effort"] = reasoning_effort
        call_id = uuid.uuid4().hex
        correlation = run_context.get()
        reservation = await self.accounting.reserve(name, correlation[0] if correlation else None) if self.accounting else None
        ids = {"run_id": correlation[0], "step_id": correlation[1]} if correlation else {}
        model_io_logger.info("%s", json.dumps({"call_id": call_id, **ids, "event": "request", "model": name, "payload": safe_data(payload)}, ensure_ascii=False), extra={"model_io_path": self._model_io_log_file})
        try:
            response = await self._client.post(
                f"{spec.base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {spec.api_key}"},
                json=payload,
            )
            try:
                data = response.json()
            except ValueError:
                data = response.text
            model_io_logger.info("%s", json.dumps({"call_id": call_id, **ids, "event": "response", "model": name, "status": response.status_code, "body": safe_data(data)}, ensure_ascii=False), extra={"model_io_path": self._model_io_log_file})
            response.raise_for_status()
            usage = data.get('usage', {}) if isinstance(data, dict) else {}
            actual = usage.get('prompt_tokens') if isinstance(usage, dict) else None
            config = self._configs[name]
            estimated = tokens.estimate(messages, tools or [], config)
            model_io_logger.info("%s", json.dumps({"call_id": call_id, **ids,
                "event": "token_usage", "model": name, "method": tokens.method(config),
                "estimated_prompt_tokens": estimated, "actual_prompt_tokens": actual,
                "estimate_error": estimated - actual if type(actual) is int else None}, ensure_ascii=False),
                extra={"model_io_path": self._model_io_log_file})
            if reservation:
                await self.accounting.settle(reservation, name, data)
        except BaseException as exc:
            if reservation:
                await self.accounting.unknown(reservation)
            model_io_logger.error("%s", json.dumps({"call_id": call_id, **ids, "event": "error", "model": name, "error": safe_text(exc)}, ensure_ascii=False), extra={"model_io_path": self._model_io_log_file})
            raise
        try:
            return ModelReply(data["choices"][0]["message"], {'usage': data.get('usage'), 'finish_reason': data['choices'][0].get('finish_reason'),
                'provider_model': data.get('model'), 'system_fingerprint': data.get('system_fingerprint')})
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError("Invalid model response: missing assistant message") from exc

    async def aclose(self) -> None:
        try:
            if self._owns_client:
                await self._client.aclose()
        finally:
            close_model_io_logging(self._model_io_log_file)
