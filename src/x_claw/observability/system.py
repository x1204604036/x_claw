from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .jsonl import JsonlLogger


def system_log_path(log_dir: Path) -> Path:
    day = datetime.now().astimezone().date().isoformat()
    return log_dir / "system" / f"system_{day}.jsonl"


def write_system_event(
    log_dir: Path,
    event_type: str,
    payload: dict[str, Any],
    *,
    source: str,
    session_id: str | None = None,
    run_id: str | None = None,
    request_id: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    step: int | None = None,
    timestamp: str | None = None,
) -> Path:
    path = system_log_path(log_dir)
    JsonlLogger(path).write(
        {
            "timestamp": timestamp or _utc_now(),
            "category": "system",
            "event": event_type,
            "source": source,
            "session_id": session_id,
            "run_id": run_id,
            "request_id": request_id,
            "provider": provider,
            "model": model,
            "step": step,
            "payload": summarize_system_payload(event_type, payload),
        }
    )
    return path


def summarize_system_payload(event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    if event_type == "model.stream.delta":
        return {
            "chunk_index": payload.get("chunk_index"),
            "output_chars": payload.get("output_chars"),
        }
    return _summarize(payload)


def _summarize(value: Any, *, key: str = "") -> Any:
    lowered = key.lower()
    if any(
        marker in lowered
        for marker in (
            "api_key",
            "authorization",
            "password",
            "secret",
            "access_token",
            "refresh_token",
            "id_token",
        )
    ):
        return "***REDACTED***"
    if isinstance(value, dict):
        return {str(k): _summarize(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        if key.lower() in {"messages", "context", "tool_calls", "results"}:
            return {"count": len(value)}
        return [_summarize(item) for item in value]
    if isinstance(value, str):
        if lowered in {
            "content",
            "query",
            "result",
            "objective",
            "summary",
            "expected_output",
        }:
            return {"chars": len(value)}
        if len(value) > 1000:
            return value[:1000] + "…[truncated]"
    return value


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()
