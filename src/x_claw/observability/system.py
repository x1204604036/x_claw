from __future__ import annotations

from threading import RLock
from pathlib import Path
from typing import Any

from ..storage.time import beijing_date, beijing_now
from .jsonl import JsonlLogger
from .location import caller_location


def system_log_path(log_dir: Path) -> Path:
    day = beijing_date()
    return log_dir / "system" / f"system_{day}.jsonl"


class SystemEventLogger:
    """Thread-safe structured system logger with Beijing-date rotation."""

    def __init__(self, log_dir: Path) -> None:
        self.log_dir = log_dir.resolve()
        self._writers: dict[Path, JsonlLogger] = {}
        self._lock = RLock()

    @property
    def path(self) -> Path:
        return system_log_path(self.log_dir)

    def info(
        self,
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
        code_location: dict[str, Any] | None = None,
    ) -> Path:
        path = self.path
        location = code_location or caller_location(skip=1)
        with self._lock:
            writer = self._writers.get(path)
            if writer is None:
                writer = JsonlLogger(path)
                self._writers[path] = writer
        writer.write(
            {
                "timestamp": timestamp or _beijing_now(),
                "category": "system",
                "event": event_type,
                "source": source,
                "session_id": session_id,
                "run_id": run_id,
                "request_id": request_id,
                "provider": provider,
                "model": model,
                "step": step,
                **location,
                "payload": summarize_system_payload(event_type, payload),
            }
        )
        return path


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
    code_location: dict[str, Any] | None = None,
) -> Path:
    from .loggers import logging_manager_for

    return logging_manager_for(log_dir).system.info(
        event_type,
        payload,
        source=source,
        session_id=session_id,
        run_id=run_id,
        request_id=request_id,
        provider=provider,
        model=model,
        step=step,
        timestamp=timestamp,
        code_location=code_location or caller_location(skip=1),
    )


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


def _beijing_now() -> str:
    return beijing_now().isoformat(timespec="milliseconds")
