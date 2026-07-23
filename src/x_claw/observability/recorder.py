from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from ..core.models import Message
from ..storage.runs import RunStore
from ..storage.sessions import SessionStore
from ..storage.time import utc_now
from .jsonl import JsonlLogger


class RunRecorder:
    def __init__(
        self,
        session_id: str,
        run_id: str,
        session_store: SessionStore,
        run_store: RunStore,
        log_dir: Path,
        request_id: str | None = None,
    ) -> None:
        self.session_id = session_id
        self.run_id = run_id
        self.session_store = session_store
        self.run_store = run_store
        self.request_id = request_id
        day = datetime.now().astimezone().date().isoformat()
        self.log_path = log_dir / f"x_claw_{day}.jsonl"
        self.logger = JsonlLogger(self.log_path)

    def emit(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        step: int | None = None,
    ) -> None:
        created_at = utc_now()
        safe_payload = _sanitize(payload)
        if self.request_id:
            safe_payload = {"request_id": self.request_id, **safe_payload}
        self.run_store.add_event(
            self.run_id,
            self.session_id,
            event_type,
            safe_payload,
            step=step,
            created_at=created_at,
        )
        self.logger.write(
            {
                "timestamp": created_at,
                "event": event_type,
                "session_id": self.session_id,
                "run_id": self.run_id,
                "request_id": self.request_id,
                "step": step,
                "payload": safe_payload,
            }
        )

    def record_message(self, message: Message, *, step: int | None = None) -> None:
        self.session_store.append_message(
            self.session_id,
            message,
            run_id=self.run_id,
            step=step,
        )


def _sanitize(value: Any, *, key: str = "") -> Any:
    lowered = key.lower()
    if any(marker in lowered for marker in ("api_key", "authorization", "password", "secret")):
        return "***REDACTED***"
    if isinstance(value, dict):
        return {str(k): _sanitize(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize(item) for item in value]
    if isinstance(value, str) and len(value) > 4000:
        return value[:4000] + "…[truncated]"
    return value
