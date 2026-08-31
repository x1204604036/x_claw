"""Small helper for attaching the emitting code location to JSONL logs."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[3]


def caller_location(*, skip: int = 0) -> dict[str, Any]:
    frame = inspect.currentframe()
    try:
        for _ in range(skip + 1):
            if frame is None:
                return _unknown_location()
            frame = frame.f_back
        if frame is None:
            return _unknown_location()
        path = Path(frame.f_code.co_filename).resolve()
        try:
            display_path = str(path.relative_to(_PROJECT_ROOT))
        except ValueError:
            display_path = str(path)
        return {
            "code_file": display_path,
            "code_function": frame.f_code.co_name,
            "code_line": frame.f_lineno,
        }
    finally:
        del frame


def _unknown_location() -> dict[str, Any]:
    return {"code_file": None, "code_function": None, "code_line": None}
