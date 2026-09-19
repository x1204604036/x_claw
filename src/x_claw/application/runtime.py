"""Deprecated compatibility access to explicitly installed services."""

from . import services


def get_runtime():
    return services
