from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any, Sequence

from ..core.context import estimate_message_tokens, estimate_text_tokens
from ..core.models import Message, ModelResponse
from ..storage.time import beijing_date, beijing_now
from .jsonl import JsonlLogger
from .location import caller_location


@dataclass(frozen=True, slots=True)
class ModelRequestSnapshot:
    """Immutable copy of the exact payload prepared for one logical model call."""

    model_call_id: str
    captured_at: str
    provider: str
    model: str
    stage: str
    step: int | None
    _messages_json: str
    _tools_json: str
    estimated_input_tokens: int
    _prompt_sections_json: str = "[]"
    fallback_from: str | None = None
    fallback_reason: str | None = None

    @classmethod
    def capture(
        cls,
        *,
        provider: str,
        model: str,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
        stage: str = "agent_loop",
        step: int | None = None,
        model_call_id: str | None = None,
        captured_at: str | None = None,
        fallback_from: str | None = None,
        fallback_reason: str | None = None,
        prompt_sections: Sequence[dict[str, Any]] = (),
    ) -> ModelRequestSnapshot:
        estimated_input_tokens = sum(estimate_message_tokens(item) for item in messages)
        estimated_input_tokens += estimate_text_tokens(
            json.dumps(tools, ensure_ascii=False, default=str)
        )
        return cls(
            model_call_id=model_call_id or uuid.uuid4().hex,
            captured_at=captured_at or _beijing_now(),
            provider=provider,
            model=model,
            stage=stage,
            step=step,
            _messages_json=json.dumps(
                [_message_payload(message) for message in messages],
                ensure_ascii=False,
                default=str,
            ),
            _tools_json=json.dumps(list(tools), ensure_ascii=False, default=str),
            estimated_input_tokens=estimated_input_tokens,
            _prompt_sections_json=json.dumps(
                list(prompt_sections),
                ensure_ascii=False,
                default=str,
            ),
            fallback_from=fallback_from,
            fallback_reason=fallback_reason,
        )

    @property
    def messages(self) -> list[dict[str, Any]]:
        return json.loads(self._messages_json)

    @property
    def tool_schemas(self) -> list[dict[str, Any]]:
        return json.loads(self._tools_json)

    @property
    def system_prompt(self) -> str | None:
        for message in self.messages:
            if message["role"] == "system":
                return message["content"]
        return None

    @property
    def prompt_sections(self) -> list[dict[str, Any]]:
        return json.loads(self._prompt_sections_json)

    def to_log_payload(self) -> dict[str, Any]:
        messages = self.messages
        return {
            "model_call_id": self.model_call_id,
            "snapshot_captured_at": self.captured_at,
            "provider": self.provider,
            "model": self.model,
            "stage": self.stage,
            "step": self.step,
            "messages": messages,
            "message_count": len(messages),
            "tool_schemas": self.tool_schemas,
            "prompt_sections": self.prompt_sections,
            "fallback_from": self.fallback_from,
            "fallback_reason": self.fallback_reason,
        }


def model_call_log_path(log_dir: Path) -> Path:
    day = beijing_date()
    return log_dir / "model_calls" / f"model_calls_{day}.jsonl"


class ModelCallLogger:
    def __init__(self, log_dir: Path) -> None:
        self.log_dir = log_dir.resolve()
        self._writers: dict[Path, JsonlLogger] = {}
        self._lock = RLock()

    @property
    def path(self) -> Path:
        return model_call_log_path(self.log_dir)

    def _writer(self) -> JsonlLogger:
        path = self.path
        with self._lock:
            writer = self._writers.get(path)
            if writer is None:
                writer = JsonlLogger(path)
                self._writers[path] = writer
            return writer

    def write(
        self,
        *,
        session_id: str,
        run_id: str,
        request_id: str | None,
        agent_name: str | None,
        provider: str,
        model: str,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
        status: str,
        step: int | None = None,
        stage: str = "agent_loop",
        response: ModelResponse | None = None,
        error: dict[str, Any] | None = None,
        duration_ms: float | None = None,
        time_to_first_token_ms: float | None = None,
        chunk_count: int = 0,
        partial_output: str = "",
        code_location: dict[str, Any] | None = None,
        snapshot: ModelRequestSnapshot | None = None,
    ) -> None:
        snapshot = snapshot or ModelRequestSnapshot.capture(
            provider=provider,
            model=model,
            messages=messages,
            tools=tools,
            stage=stage,
            step=step,
        )
        snapshot_payload = snapshot.to_log_payload()
        input_tokens = response.usage.input_tokens if response else 0
        output_tokens = response.usage.output_tokens if response else 0
        output = _message_payload(response.message) if response else None
        location = code_location or caller_location(skip=1)
        self._writer().write(
            _sanitize_model_log(
                {
                    "timestamp": _beijing_now(),
                    "category": "model_call",
                    "event": "model.call",
                    "status": status,
                    **snapshot_payload,
                    "session_id": session_id,
                    "run_id": run_id,
                    "request_id": request_id,
                    "agent": agent_name,
                    **location,
                    "output": output,
                    "partial_output": partial_output or None,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "total_tokens": input_tokens + output_tokens,
                    "estimated_input_tokens": snapshot.estimated_input_tokens,
                    "duration_ms": duration_ms,
                    "time_to_first_token_ms": time_to_first_token_ms,
                    "chunk_count": chunk_count,
                    "attempt_count": _attempt_count(response, error),
                    "attempts": _attempt_count(response, error),
                    "retry_count": max(_attempt_count(response, error) - 1, 0),
                    "queue_wait_ms": response.queue_wait_ms if response else None,
                    "finish_reason": response.finish_reason if response else None,
                    "error": error,
                }
            )
        )


def _attempt_count(
    response: ModelResponse | None,
    error: dict[str, Any] | None,
) -> int:
    if response is not None:
        return max(1, response.attempts)
    if error is not None:
        return max(1, int(error.get("attempts", 1)))
    return 1


def _message_payload(message: Message) -> dict[str, Any]:
    return {
        "role": message.role,
        "content": message.content,
        "tool_calls": [
            {
                "id": call.id,
                "name": call.name,
                "arguments": call.arguments,
            }
            for call in message.tool_calls
        ],
        "tool_call_id": message.tool_call_id,
        "name": message.name,
    }


def _sanitize_model_log(value: Any, *, key: str = "") -> Any:
    lowered = key.lower()
    if any(
        marker in lowered
        for marker in ("api_key", "authorization", "password", "secret")
    ):
        return "***REDACTED***"
    if isinstance(value, dict):
        return {str(k): _sanitize_model_log(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_model_log(item) for item in value]
    if isinstance(value, str) and len(value) > 20_000:
        value = value[:20_000] + "…[truncated]"
    if isinstance(value, str):
        value = re.sub(
            r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]+",
            r"\1 ***REDACTED***",
            value,
        )
        value = re.sub(
            r"(?i)\b(api[_ -]?key|access[_ -]?token|password|secret)\s*[:=]\s*([^\s,;]+)",
            r"\1=***REDACTED***",
            value,
        )
        value = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}\b", "***REDACTED***", value)
    return value


def _beijing_now() -> str:
    return beijing_now().isoformat(timespec="milliseconds")
