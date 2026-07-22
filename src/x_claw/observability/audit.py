from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from ..storage.time import utc_now
from .jsonl import JsonlLogger


def write_audit_event(
    log_dir: Path,
    event_type: str,
    payload: dict[str, Any],
    *,
    session_id: str | None = None,
    run_id: str | None = None,
) -> Path:
    day = datetime.now().astimezone().date().isoformat()
    path = log_dir / f"x_claw_{day}.jsonl"
    JsonlLogger(path).write(
        {
            "timestamp": utc_now(),
            "event": event_type,
            "session_id": session_id,
            "run_id": run_id,
            "step": None,
            "payload": payload,
        }
    )
    return path

