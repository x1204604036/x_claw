"""Side-effect-free compatibility exports for application assembly."""

from __future__ import annotations

from pathlib import Path

from .bootstrap import ApplicationServices, build_application
from .providers import create_provider


def initialize_dependencies(
    config_path: str | Path | None = None,
    *,
    provider_factory=create_provider,
) -> ApplicationServices:
    """Compatibility wrapper; callers must retain the returned services."""
    return build_application(config_path, provider_factory=provider_factory)


__all__ = [
    "ApplicationServices",
    "build_application",
    "initialize_dependencies",
]
