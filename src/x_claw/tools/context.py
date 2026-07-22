from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

ApprovalHandler = Callable[[str, dict[str, Any], "ToolContext"], Awaitable[bool]]


@dataclass(frozen=True, slots=True)
class ToolContext:
    session_id: str
    run_id: str
    workspace: Path
    artifact_dir: Path
    tool_call_id: str = ""
    timeout_seconds: float = 30.0
    max_result_chars: int = 20000
    max_file_read_bytes: int = 1024 * 1024
    max_search_results: int = 100
    approval_handler: ApprovalHandler | None = None

    def for_call(self, tool_call_id: str) -> "ToolContext":
        return replace(self, tool_call_id=tool_call_id)

