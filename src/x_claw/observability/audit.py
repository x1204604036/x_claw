from __future__ import annotations

from pathlib import Path
from typing import Any

from .location import caller_location
from .loggers import logging_manager_for


def write_audit_event(
    log_dir: Path,
    event_type: str,
    payload: dict[str, Any],
    *,
    session_id: str | None = None,
    run_id: str | None = None,
) -> Path:
    return logging_manager_for(log_dir).audit.info(
        event_type,
        payload,
        session_id=session_id,
        run_id=run_id,
        code_location=caller_location(skip=1),
    )
