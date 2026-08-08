from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from collections.abc import Callable
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ..core.models import Message, ModelResponse
from .model_calls import ModelCallLogger
from .system import system_log_path, write_system_event

if TYPE_CHECKING:
    from ..storage.runs import RunStore
    from ..storage.sessions import SessionStore

EventListener = Callable[[str, dict[str, Any], int | None, str], None]


class RunRecorder:
    def __init__(
        self,
        session_id: str,
        run_id: str,
        session_store: SessionStore,
        run_store: RunStore,
        log_dir: Path,
        request_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        source: str = "runtime",
        agent_name: str | None = None,
        event_listener: EventListener | None = None,
    ) -> None:
        self.session_id = session_id
        self.run_id = run_id
        self.session_store = session_store
        self.run_store = run_store
        self.request_id = request_id
        self.provider = provider
        self.model = model
        self.source = source
        self.agent_name = agent_name
        self.event_listener = event_listener
        self.log_dir = log_dir
        self.system_log_path = system_log_path(log_dir)
        self.model_logger = ModelCallLogger(log_dir)
        self.model_log_path = self.model_logger.path
        # Backwards-compatible alias: TurnResult.log_path now points to system logs.
        self.log_path = self.system_log_path

    def emit(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        step: int | None = None,
    ) -> None:
        created_at = datetime.now(UTC).isoformat()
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
        if event_type != "model.stream.delta":
            write_system_event(
                self.log_dir,
                event_type,
                safe_payload,
                source=self.source,
                session_id=self.session_id,
                run_id=self.run_id,
                request_id=self.request_id,
                provider=self.provider,
                model=self.model,
                step=step,
                timestamp=created_at,
            )
        if self.event_listener is not None:
            try:
                self.event_listener(event_type, safe_payload, step, self.run_id)
            except Exception:
                # Live UI updates must never make the persisted run fail.
                pass

    def record_message(self, message: Message, *, step: int | None = None) -> None:
        self.session_store.append_message(
            self.session_id,
            message,
            run_id=self.run_id,
            step=step,
        )

    def record_model_call(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
        *,
        status: str,
        step: int | None = None,
        stage: str = "agent_loop",
        response: ModelResponse | None = None,
        error: dict[str, Any] | None = None,
        duration_ms: float | None = None,
        time_to_first_token_ms: float | None = None,
        chunk_count: int = 0,
        partial_output: str = "",
    ) -> None:
        if not self.provider or not self.model:
            return
        self.model_logger.write(
            session_id=self.session_id,
            run_id=self.run_id,
            request_id=self.request_id,
            agent_name=self.agent_name,
            provider=self.provider,
            model=self.model,
            messages=messages,
            tools=tools,
            status=status,
            step=step,
            stage=stage,
            response=response,
            error=error,
            duration_ms=duration_ms,
            time_to_first_token_ms=time_to_first_token_ms,
            chunk_count=chunk_count,
            partial_output=partial_output,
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
