"""Process-level configuration and domain runtime coordination."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Callable, TypeVar, cast

from ..providers import create_provider


T = TypeVar("T")


class RuntimeAlreadyInitialized(RuntimeError):
    """Raised when startup settings change after runtime resolution."""


class RuntimeInitializationError(RuntimeError):
    """Raised when runtime domains recursively depend on each other."""


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    config_path: str | Path | None
    provider_factory: Callable


_lock = RLock()
_settings = RuntimeSettings(None, create_provider)
_domains: dict[str, object] = {}
_resolving: list[str] = []


def configure(
    config_path: str | Path | None = None,
    *,
    provider_factory: Callable = create_provider,
) -> None:
    """Record startup inputs before the first domain is resolved."""
    global _settings
    with _lock:
        if _domains:
            raise RuntimeAlreadyInitialized(
                "运行时已初始化；如需更换配置，请先调用 reset()"
            )
        _settings = RuntimeSettings(config_path, provider_factory)


def resolve_domain(name: str, builder: Callable[[RuntimeSettings], T]) -> T:
    """Build and cache a named runtime domain."""
    with _lock:
        if name in _domains:
            return cast(T, _domains[name])
        if name in _resolving:
            chain = " -> ".join((*_resolving, name))
            raise RuntimeInitializationError(f"运行时存在递归依赖：{chain}")
        _resolving.append(name)
        try:
            instance = builder(_settings)
        finally:
            _resolving.pop()
        _domains[name] = instance
        return instance


def initialize() -> None:
    """Resolve the top-level application runtime."""
    from ..application.runtime import get_runtime

    get_runtime()


def is_initialized() -> bool:
    with _lock:
        return bool(_domains)


def reset() -> None:
    """Discard all cached domains and restore default startup settings."""
    global _settings
    with _lock:
        _domains.clear()
        _resolving.clear()
        _settings = RuntimeSettings(None, create_provider)
        from .proxy import reset_all_proxies

        reset_all_proxies()
