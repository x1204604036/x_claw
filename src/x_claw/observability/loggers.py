"""Process-wide, thread-safe structured loggers."""

from __future__ import annotations

from pathlib import Path
from threading import RLock
from typing import Any

from .location import caller_location
from .model_calls import ModelCallLogger
from .system import SystemEventLogger


class AuditEventLogger:
    def __init__(self, system: SystemEventLogger) -> None:
        self._system = system

    def info(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        session_id: str | None = None,
        run_id: str | None = None,
        code_location: dict[str, Any] | None = None,
    ) -> Path:
        return self._system.info(
            event_type,
            payload,
            source="audit",
            session_id=session_id,
            run_id=run_id,
            code_location=code_location or caller_location(skip=1),
        )


class LoggingManager:
    """Long-lived logger collection for one application workspace."""

    def __init__(self, log_dir: Path) -> None:
        self.log_dir = log_dir.resolve()
        self.system = SystemEventLogger(self.log_dir)
        self.audit = AuditEventLogger(self.system)
        self.model = ModelCallLogger(self.log_dir)


_managers: dict[Path, LoggingManager] = {}
_manager_lock = RLock()
_default_manager: LoggingManager | None = None


def logging_manager_for(log_dir: Path) -> LoggingManager:
    """Return the single shared manager for a resolved log directory."""
    path = log_dir.resolve()
    with _manager_lock:
        manager = _managers.get(path)
        if manager is None:
            manager = LoggingManager(path)
            _managers[path] = manager
        return manager


def configure_logging(log_dir: Path) -> LoggingManager:
    """Select the process logger once during application initialization."""
    global _default_manager
    manager = logging_manager_for(log_dir)
    with _manager_lock:
        _default_manager = manager
    return manager


def get_logging_manager() -> LoggingManager:
    with _manager_lock:
        if _default_manager is None:
            raise RuntimeError("日志尚未初始化，请先调用 configure_logging()")
        return _default_manager


class _LoggerProxy:
    def __init__(self, channel: str) -> None:
        self._channel = channel

    def __getattr__(self, name: str):
        return getattr(getattr(get_logging_manager(), self._channel), name)

    def info(self, event_type: str, payload: dict[str, Any], **context):
        context.setdefault("code_location", caller_location(skip=1))
        logger = getattr(get_logging_manager(), self._channel)
        return logger.info(event_type, payload, **context)


system_logger = _LoggerProxy("system")
audit_logger = _LoggerProxy("audit")
model_logger = _LoggerProxy("model")
