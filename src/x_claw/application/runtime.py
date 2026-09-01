"""Shared application orchestration instances for the running process."""

from dataclasses import dataclass

from ..agents.runtime import get_runtime as get_agent_runtime
from ..providers.runtime import get_runtime as get_provider_runtime
from ..runtime import LazyProxy, RuntimeSettings, resolve_domain
from ..runtime.config import get_config
from ..storage.runtime import get_runtime as get_storage_runtime
from ..tools.runtime import get_runtime as get_tool_runtime
from .conversation import ConversationService
from .inbox import AgentInbox
from .multi_agent import MultiAgentDependencies, MultiAgentExecutor
from .request_tasks import RequestTaskService
from .routing import RoutingService
from .turn import TurnExecutor


@dataclass(frozen=True, slots=True)
class ApplicationRuntime:
    routing: RoutingService
    request_tasks: RequestTaskService
    inbox: AgentInbox
    turn_executor: TurnExecutor
    multi_agent_executor: MultiAgentExecutor
    conversations: ConversationService


def _build(settings: RuntimeSettings) -> ApplicationRuntime:
    config = get_config()
    storage = get_storage_runtime()
    agents = get_agent_runtime().agents
    models = get_provider_runtime().models
    tools = get_tool_runtime().tools
    routing = RoutingService()
    request_tasks = RequestTaskService()
    inbox = AgentInbox(request_tasks)
    turn_executor = TurnExecutor(
        config,
        storage.sessions,
        storage.runs,
        storage.memories,
        storage.summaries,
        tools,
    )
    multi_agent_executor = MultiAgentExecutor(
        MultiAgentDependencies(
            config=config,
            sessions=storage.sessions,
            runs=storage.runs,
            tasks=storage.agent_tasks,
            agents=agents,
            models=models,
            turns=turn_executor,
        )
    )
    conversations = ConversationService(
        config,
        agents,
        routing,
        models,
        inbox,
        turn_executor,
        multi_executor=multi_agent_executor,
    )
    return ApplicationRuntime(
        routing,
        request_tasks,
        inbox,
        turn_executor,
        multi_agent_executor,
        conversations,
    )


def get_runtime() -> ApplicationRuntime:
    return resolve_domain("application", _build)


routing = LazyProxy("routing", lambda: get_runtime().routing)
request_tasks = LazyProxy("request_tasks", lambda: get_runtime().request_tasks)
inbox = LazyProxy("inbox", lambda: get_runtime().inbox)
turn_executor = LazyProxy("turn_executor", lambda: get_runtime().turn_executor)
multi_agent_executor = LazyProxy(
    "multi_agent_executor", lambda: get_runtime().multi_agent_executor
)
conversations = LazyProxy("conversations", lambda: get_runtime().conversations)

