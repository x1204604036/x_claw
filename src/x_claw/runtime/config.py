"""Deprecated configuration compatibility accessor."""

from ..application import services


def get_config():
    return services.config


__all__ = ["get_config"]
