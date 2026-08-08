from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Sequence

from ..core.context import estimate_message_tokens, estimate_text_tokens
from ..core.models import Message, ModelResponse
from .jsonl import JsonlLogger


def model_call_log_path(log_dir: Path) -> Path:
    day = datetime.now().astimezone().date().isoformat()
    return log_dir / "model_calls" / f"model_calls_{day}.jsonl"


class ModelCallLogger:
    def __init__(self, log_dir: Path) -> None:
        self.path = model_call_log_path(log_dir)
        self.logger = JsonlLogger(self.path)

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
    ) -> None:
        serialized = [_message_payload(message) for message in messages]
        input_message = serialized[-1] if serialized else None
        context = serialized[:-1] if serialized else []
        estimated_input_tokens = sum(estimate_message_tokens(item) for item in messages)
        estimated_input_tokens += estimate_text_tokens(
            json.dumps(tools, ensure_ascii=False, default=str)
        )
        input_tokens = response.usage.input_tokens if response else 0
        output_tokens = response.usage.output_tokens if response else 0
        output = _message_payload(response.message) if response else None
        self.logger.write(
            _sanitize_model_log(
                {
                    "timestamp": _utc_now(),
                    "category": "model_call",
                    "event": "model.call",
                    "status": status,
                    "stage": stage,
                    "session_id": session_id,
                    "run_id": run_id,
                    "request_id": request_id,
                    "agent": agent_name,
                    "provider": provider,
                    "model": model,
                    "step": step,
                    "input": input_message,
                    "context": context,
                    "context_message_count": len(context),
                    "messages": serialized,
                    "tool_schemas": list(tools),
                    "output": output,
                    "partial_output": partial_output or None,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "total_tokens": input_tokens + output_tokens,
                    "estimated_input_tokens": estimated_input_tokens,
                    "duration_ms": duration_ms,
                    "time_to_first_token_ms": time_to_first_token_ms,
                    "chunk_count": chunk_count,
                    "attempts": response.attempts if response else None,
                    "retry_count": response.retry_count if response else None,
                    "queue_wait_ms": response.queue_wait_ms if response else None,
                    "finish_reason": response.finish_reason if response else None,
                    "error": error,
                }
            )
        )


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


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()
