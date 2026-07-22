from __future__ import annotations

from typing import Any, Protocol

from .models import Message


class RuntimeObserver(Protocol):
    def emit(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        step: int | None = None,
    ) -> None: ...

    def record_message(self, message: Message, *, step: int | None = None) -> None: ...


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

