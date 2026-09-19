"""Deprecated compatibility access to explicitly installed services."""

from ..application import services


def get_runtime():
    return services
