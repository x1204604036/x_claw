"""Deprecated compatibility lifecycle backed by explicit services."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from ..application import bootstrap


class RuntimeAlreadyInitialized(RuntimeError):
    pass


class RuntimeInitializationError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    config_path: str | Path | None


_settings = RuntimeSettings(None)
_initialized = False


def configure(
    config_path: str | Path | None = None,
) -> None:
    global _settings
    _settings = RuntimeSettings(config_path)


def initialize() -> None:
    global _initialized
    bootstrap.initialize(_settings.config_path)
    _initialized = True


def is_initialized() -> bool:
    return _initialized


def reset() -> None:
    global _initialized, _settings
    _initialized = False
    _settings = RuntimeSettings(None)


def resolve_domain(name, builder):
    raise RuntimeInitializationError("领域运行时已移除；请使用 application.services")
