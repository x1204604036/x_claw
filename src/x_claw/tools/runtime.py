"""Shared Tool registry for the running process."""

from dataclasses import dataclass

from ..retrieval.query import KnowledgeRetriever
from ..retrieval.runtime import get_runtime as get_retrieval_runtime
from ..runtime import LazyProxy, RuntimeSettings, resolve_domain
from ..runtime.config import get_config
from .factory import build_tool_registry
from .registry import ToolRegistry


@dataclass(frozen=True, slots=True)
class ToolRuntime:
    tools: ToolRegistry
    knowledge_retriever: KnowledgeRetriever


def _build(settings: RuntimeSettings) -> ToolRuntime:
    config = get_config()
    retriever = get_retrieval_runtime().knowledge_retriever
    return ToolRuntime(
        build_tool_registry(config, knowledge_retriever=retriever),
        retriever,
    )


def get_runtime() -> ToolRuntime:
    return resolve_domain("tools", _build)


tools = LazyProxy("tools", lambda: get_runtime().tools)

