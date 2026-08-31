from __future__ import annotations

from pathlib import Path
from collections.abc import Callable
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ..core.models import Message, ModelResponse
from ..core.events import AgentEvent, EventType
from .location import caller_location
from .loggers import logging_manager_for
from .model_calls import ModelRequestSnapshot
from ..storage.time import beijing_now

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
        source: str = "agent",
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
        loggers = logging_manager_for(log_dir)
        self.system_logger = loggers.system
        self.model_logger = loggers.model
        self.system_log_path = self.system_logger.path
        self.model_log_path = self.model_logger.path
        self.prompt_sections: tuple[dict[str, Any], ...] = ()
        # Backwards-compatible alias: TurnResult.log_path now points to system logs.
        self.log_path = self.system_log_path

    def emit(
        self,
        event_type: str | EventType,
        payload: dict[str, Any],
        *,
        step: int | None = None,
    ) -> None:
        event_name = event_type.value if isinstance(event_type, EventType) else event_type
        created_at = beijing_now().isoformat(timespec="milliseconds")
        code_location = caller_location(skip=1)
        safe_payload = _sanitize(payload)
        if self.request_id:
            safe_payload = {"request_id": self.request_id, **safe_payload}
        self.run_store.add_event(
            self.run_id,
            self.session_id,
            event_name,
            safe_payload,
            step=step,
            created_at=created_at,
        )
        if event_name != "model.stream.delta":
            self.system_logger.info(
                event_name,
                safe_payload,
                source=self.source,
                session_id=self.session_id,
                run_id=self.run_id,
                request_id=self.request_id,
                provider=self.provider,
                model=self.model,
                step=step,
                timestamp=created_at,
                code_location=code_location,
            )
        if self.event_listener is not None:
            try:
                self.event_listener(event_name, safe_payload, step, self.run_id)
            except Exception:
                # Live UI updates must never make the persisted run fail.
                pass

    def emit_event(self, event: AgentEvent) -> None:
        self.emit(event.event_type, event.payload, step=event.step)

    def record_message(self, message: Message, *, step: int | None = None) -> None:
        self.session_store.append_message(
            self.session_id,
            message,
            run_id=self.run_id,
            step=step,
        )

    def set_prompt_sections(self, sections: Sequence[dict[str, Any]]) -> None:
        self.prompt_sections = tuple(dict(section) for section in sections)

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
        snapshot: ModelRequestSnapshot | None = None,
    ) -> None:
        if not self.provider or not self.model:
            return
        code_location = caller_location(skip=1)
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
            code_location=code_location,
            snapshot=snapshot,
        )

    def capture_model_request(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
        *,
        step: int | None = None,
        stage: str = "agent_loop",
        fallback_from: str | None = None,
        fallback_reason: str | None = None,
        provider: str | None = None,
        model: str | None = None,
    ) -> ModelRequestSnapshot | None:
        if not self.provider or not self.model:
            return None
        return ModelRequestSnapshot.capture(
            provider=provider or self.provider,
            model=model or self.model,
            messages=messages,
            tools=tools,
            step=step,
            stage=stage,
            fallback_from=fallback_from,
            fallback_reason=fallback_reason,
            prompt_sections=self.prompt_sections,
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
