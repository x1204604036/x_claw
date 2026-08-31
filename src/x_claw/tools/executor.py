from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core.events import RuntimeObserver
from ..core.models import ToolCall
from .context import ToolContext
from .policy import ToolPolicy
from .registry import ToolRegistry
from .validation import validate_arguments


class ToolPolicyDenied(PermissionError):
    pass


class ToolApprovalDenied(PermissionError):
    pass


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    tool_call_id: str
    name: str
    success: bool
    model_content: Any
    display_data: Any
    duration_ms: float
    error: str | None = None


class ToolPipeline:
    def __init__(
        self,
        registry: ToolRegistry,
        policy: ToolPolicy,
        context: ToolContext,
    ) -> None:
        self.registry = registry
        self.policy = policy
        self.context = context

    @property
    def available_tools(self) -> set[str]:
        return self.policy.visible_tools(self.registry.names())

    async def execute(
        self,
        call: ToolCall,
        observer: RuntimeObserver,
        *,
        step: int,
    ) -> ToolOutcome:
        return await self.execute_outcome(call, observer, step=step)

    async def execute_outcome(
        self,
        call: ToolCall,
        observer: RuntimeObserver,
        *,
        step: int,
    ) -> ToolOutcome:
        tool = self.registry.get(call.name)
        action = self.policy.action_for(call.name)
        observer.emit(
            "tool.policy.checked",
            {"tool_call_id": call.id, "name": call.name, "action": action},
            step=step,
        )
        if action == "deny":
            raise ToolPolicyDenied(f"Tool Policy 禁止执行: {call.name}")
        call_context = self.context.for_call(call.id)
        validate_arguments(call.arguments, tool.input_schema)
        observer.emit(
            "tool.arguments.validated",
            {"tool_call_id": call.id, "name": call.name},
            step=step,
        )
        if action == "ask":
            approval_started_at = time.monotonic()
            observer.emit(
                "tool.approval.requested",
                {"tool_call_id": call.id, "name": call.name, "arguments": call.arguments},
                step=step,
            )
            approved = False
            if call_context.approval_handler is not None:
                approved = await call_context.approval_handler(
                    call.name,
                    call.arguments,
                    call_context,
                )
            observer.emit(
                "tool.approval.granted" if approved else "tool.approval.denied",
                {
                    "tool_call_id": call.id,
                    "name": call.name,
                    "wait_duration_ms": _elapsed_ms(approval_started_at),
                },
                step=step,
            )
            if not approved:
                raise ToolApprovalDenied(f"工具执行未获批准: {call.name}")

        started_at = time.monotonic()
        observer.emit(
            "tool.execution.started",
            {"tool_call_id": call.id, "name": call.name},
            step=step,
        )
        try:
            result = await asyncio.wait_for(
                self.registry.execute(call.name, call.arguments, call_context),
                timeout=call_context.timeout_seconds,
            )
        except Exception as exc:
            observer.emit(
                "tool.execution.failed",
                {
                    "tool_call_id": call.id,
                    "name": call.name,
                    "error": type(exc).__name__,
                    "message": str(exc),
                    "duration_ms": _elapsed_ms(started_at),
                },
                step=step,
            )
            raise
        model_content, display_data = self._normalize_result(
            result,
            call,
            observer,
            step,
        )
        duration_ms = _elapsed_ms(started_at)
        observer.emit(
            "tool.execution.completed",
            {
                "tool_call_id": call.id,
                "name": call.name,
                "duration_ms": duration_ms,
            },
            step=step,
        )
        return ToolOutcome(
            tool_call_id=call.id,
            name=call.name,
            success=True,
            model_content=model_content,
            display_data=display_data,
            duration_ms=duration_ms,
        )

    def _normalize_result(
        self,
        result: Any,
        call: ToolCall,
        observer: RuntimeObserver,
        step: int,
    ) -> tuple[Any, Any]:
        serialized = json.dumps(result, ensure_ascii=False, default=str)
        if len(serialized) <= self.context.max_result_chars:
            return result, result
        artifact_path = _write_artifact(
            self.context.artifact_dir,
            self.context.run_id,
            call.id,
            serialized,
        )
        observer.emit(
            "tool.result.truncated",
            {
                "tool_call_id": call.id,
                "name": call.name,
                "original_chars": len(serialized),
                "returned_chars": self.context.max_result_chars,
                "artifact_path": str(artifact_path),
            },
            step=step,
        )
        model_content = {
            "truncated": True,
            "original_chars": len(serialized),
            "content": serialized[: self.context.max_result_chars],
            "artifact_path": str(artifact_path),
        }
        display_data = {
            "truncated": True,
            "original_chars": len(serialized),
            "preview": serialized[: self.context.max_result_chars],
            "artifact_path": str(artifact_path),
        }
        return model_content, display_data


class ToolExecutor(ToolPipeline):
    """Compatibility API returning only the model-facing tool result."""

    async def execute(
        self,
        call: ToolCall,
        observer: RuntimeObserver,
        *,
        step: int,
    ) -> Any:
        outcome = await self.execute_outcome(call, observer, step=step)
        return outcome.model_content


def _write_artifact(root: Path, run_id: str, call_id: str, content: str) -> Path:
    safe_call_id = re.sub(r"[^a-zA-Z0-9_.-]", "_", call_id) or "tool-call"
    directory = root / run_id
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{safe_call_id}.json"
    path.write_text(content, encoding="utf-8")
    return path


def _elapsed_ms(started_at: float) -> float:
    return round((time.monotonic() - started_at) * 1000, 3)
