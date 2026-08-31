from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from .models import Message


class EventType(StrEnum):
    TURN_STARTED = "turn.started"
    TURN_ENDED = "turn.ended"
    STEP_STARTED = "step.started"
    STEP_ENDED = "step.ended"
    TOOL_STARTED = "tool.started"
    TOOL_COMPLETED = "tool.completed"
    TOOL_FAILED = "tool.failed"
    TOOL_CANCELLED = "tool.cancelled"
    TOOL_APPROVAL_GRANTED = "tool.approval.granted"
    TOOL_APPROVAL_DENIED = "tool.approval.denied"


@dataclass(frozen=True, slots=True)
class AgentEvent:
    """Typed event whose JSON payload cannot change after creation."""

    event_type: EventType
    _payload_json: str
    step: int | None = None

    @classmethod
    def create(
        cls,
        event_type: EventType,
        payload: dict[str, Any] | None = None,
        *,
        step: int | None = None,
    ) -> AgentEvent:
        return cls(
            event_type=event_type,
            _payload_json=json.dumps(payload or {}, ensure_ascii=False, default=str),
            step=step,
        )

    @property
    def payload(self) -> dict[str, Any]:
        return json.loads(self._payload_json)


class RuntimeObserver(Protocol):
    def emit(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        step: int | None = None,
    ) -> None: ...

    def record_message(self, message: Message, *, step: int | None = None) -> None: ...

    def emit_event(self, event: AgentEvent) -> None: ...


class NullObserver:
    def emit(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        step: int | None = None,
    ) -> None:
        return None

    def record_message(self, message: Message, *, step: int | None = None) -> None:
        return None

    def emit_event(self, event: AgentEvent) -> None:
        return None


def emit_agent_event(observer: RuntimeObserver, event: AgentEvent) -> None:
    emit_event = getattr(observer, "emit_event", None)
    if emit_event is not None:
        emit_event(event)
        return
    observer.emit(event.event_type.value, event.payload, step=event.step)
