"""Bounded, redacted records for a single agent run."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import re
from typing import Any


http_request_id: ContextVar[str | None] = ContextVar("http_request_id", default=None)
run_context: ContextVar[tuple[str, str] | None] = ContextVar("run_context", default=None)

_SECRET_KEY = re.compile(r"(?:api.?key|authorization|password|secret|access.?token|refresh.?token)", re.I)
_SECRET_VALUE = re.compile(r"(?i)(bearer\s+)[^\s]+|\bsk-[A-Za-z0-9_-]{8,}\b")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
MAX_TEXT = 500
MAX_ITEMS = 20
MAX_DEPTH = 5


def safe_text(value: Any, limit: int = MAX_TEXT) -> str:
    text = _SECRET_VALUE.sub(lambda match: f"{match.group(1)}[REDACTED]" if match.group(1) else "[REDACTED]", str(value))
    text = _EMAIL.sub("[EMAIL REDACTED]", text)
    text = _PHONE.sub("[PHONE REDACTED]", text)
    return text[:limit] + (f"… [{len(text) - limit} chars omitted]" if len(text) > limit else "")


def safe_data(value: Any, depth: int = 0) -> Any:
    """Store useful shape and short previews without retaining full documents."""
    if depth >= MAX_DEPTH:
        return "[nested data omitted]"
    if isinstance(value, dict):
        result = {}
        for key, item in list(value.items())[:MAX_ITEMS]:
            if _SECRET_KEY.search(str(key)):
                result[str(key)] = "[REDACTED]"
            elif key == "arguments":
                result[str(key)] = safe_arguments(item)
            elif key == "content" and isinstance(item, str) and depth > 0:
                result[str(key)] = safe_text(item)
            else:
                result[str(key)] = safe_data(item, depth + 1)
        if len(value) > MAX_ITEMS:
            result["_omitted_keys"] = len(value) - MAX_ITEMS
        return result
    if isinstance(value, (list, tuple)):
        result = [safe_data(item, depth + 1) for item in value[:MAX_ITEMS]]
        if len(value) > MAX_ITEMS:
            result.append(f"[{len(value) - MAX_ITEMS} items omitted]")
        return result
    if isinstance(value, str):
        return safe_text(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return safe_text(value)


def safe_arguments(value: Any) -> Any:
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except (ValueError, TypeError):
        return safe_text(value)
    if isinstance(parsed, dict) and "content" in parsed:
        parsed = {**parsed, "content": f"[{len(str(parsed['content']))} chars omitted]"}
    return safe_data(parsed)


@contextmanager
def model_scope(run_id: str, step_id: str):
    token = run_context.set((run_id, step_id))
    try:
        yield
    finally:
        run_context.reset(token)


class RunTracer:
    def __init__(self, store: Any, session_id: str, run_id: str):
        self.store = store
        self.session_id = session_id
        self.run_id = run_id

    async def start(self, kind: str, name: str, details: Any = None, parent_step_id: str | None = None) -> str:
        step_id = await self.store.start_step(self.session_id, self.run_id, kind, name, safe_data(details), parent_step_id)
        await self.store.trace(self.session_id, self.run_id, 0, "step_started", {"step_id": step_id, "kind": kind, "name": name})
        return step_id

    async def finish(self, step_id: str, status: str, details: Any = None, error: BaseException | None = None) -> None:
        await self.store.finish_step(step_id, status, safe_data(details), safe_text(error) if error else None)
        await self.store.trace(self.session_id, self.run_id, 0, "step_finished", {"step_id": step_id, "status": status})
