"""Shared Agent registry for the running process."""

from dataclasses import dataclass

from ..runtime import LazyProxy, RuntimeSettings, resolve_domain
from ..runtime.config import get_config
from .registry import AgentRegistry


@dataclass(frozen=True, slots=True)
class AgentRuntime:
    agents: AgentRegistry


def _build(settings: RuntimeSettings) -> AgentRuntime:
    return AgentRuntime(AgentRegistry(get_config().agents.values()))


def get_runtime() -> AgentRuntime:
    return resolve_domain("agents", _build)


agents = LazyProxy("agents", lambda: get_runtime().agents)

