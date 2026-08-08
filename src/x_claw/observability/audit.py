from __future__ import annotations

from pathlib import Path
from typing import Any

from .system import write_system_event


def write_audit_event(
    log_dir: Path,
    event_type: str,
    payload: dict[str, Any],
    *,
    session_id: str | None = None,
    run_id: str | None = None,
) -> Path:
    return write_system_event(
        log_dir,
        event_type,
        payload,
        source="audit",
        session_id=session_id,
        run_id=run_id,
    )
