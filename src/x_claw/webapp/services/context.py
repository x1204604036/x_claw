"""Compatibility exports for the application context loader."""

from ...application.context import MemoryContext, MemoryContextLoader

MemoryContextService = MemoryContextLoader

__all__ = ["MemoryContext", "MemoryContextLoader", "MemoryContextService"]
