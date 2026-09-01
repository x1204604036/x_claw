"""Shared memory instances for the running process."""

from dataclasses import dataclass

from ..application.context import MemoryContextLoader
from ..runtime import LazyProxy, RuntimeSettings, resolve_domain
from ..runtime.config import get_config
from ..storage.memories import MemoryStore
from ..storage.runtime import get_runtime as get_storage_runtime


@dataclass(frozen=True, slots=True)
class MemoryRuntime:
    memories: MemoryStore
    memory_context: MemoryContextLoader


def _build(settings: RuntimeSettings) -> MemoryRuntime:
    config = get_config()
    memories = get_storage_runtime().memories
    return MemoryRuntime(memories, MemoryContextLoader(config, memories))


def get_runtime() -> MemoryRuntime:
    return resolve_domain("memory", _build)


memories = LazyProxy("memories", lambda: get_runtime().memories)
memory_context = LazyProxy("memory_context", lambda: get_runtime().memory_context)

