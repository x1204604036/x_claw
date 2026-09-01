"""Lazy application configuration."""

from ..config import AppConfig
from .lifecycle import RuntimeSettings, resolve_domain
from .proxy import LazyProxy


def _build(settings: RuntimeSettings) -> AppConfig:
    return AppConfig.load(settings.config_path)


def get_config() -> AppConfig:
    return resolve_domain("config", _build)


config = LazyProxy("config", get_config)

__all__ = ["config", "get_config"]
