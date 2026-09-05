"""Shared model provider manager for the running process."""

from dataclasses import dataclass

from ..runtime import RuntimeSettings, resolve_domain
from ..runtime.config import get_config
from .manager import ProviderManager


@dataclass(frozen=True, slots=True)
class ProviderRuntime:
    models: ProviderManager


def _build(settings: RuntimeSettings) -> ProviderRuntime:
    return ProviderRuntime(ProviderManager(get_config(), settings.provider_factory))


def get_runtime() -> ProviderRuntime:
    return resolve_domain("providers", _build)
