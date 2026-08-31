"""Named application dependencies initialized once when the process starts."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from .agents import AgentRegistry
from .application.context import MemoryContextLoader
from .application.conversation import ConversationService
from .application.inbox import AgentInbox
from .application.intent import IntentService
from .application.multi_agent import execute_multi_run
from .application.request_tasks import RequestTaskService
from .application.turn import TurnExecutor
from .config import AppConfig
from .observability import configure_logging
from .providers import ProviderManager, create_provider
from .storage import (
    AgentTaskStore,
    ApprovalStore,
    Database,
    RunStore,
    SessionStore,
    SummaryStore,
    create_memory_store,
)
from .tools import build_tool_registry


def initialize_dependencies(
    config_path: str | Path | None = None,
    *,
    provider_factory=create_provider,
) -> None:
    """Build the single application dependency graph for this process."""
    global config
    global database
    global session_service
    global run_service
    global memory_store
    global summary_service
    global agent_task_store
    global approval_service
    global agent_service
    global model_service
    global tool_service
    global memory_service
    global intent_service
    global conversation_service
    global turn_executor
    global request_task_service
    global agent_inbox

    config = AppConfig.load(config_path)
    configure_logging(config.workspace / "logs")

    database = Database(config.workspace / "x_claw.db")
    database.initialize()
    session_service = SessionStore(database)
    run_service = RunStore(database)
    run_service.recover_interrupted()
    memory_store = create_memory_store(config, database)
    summary_service = SummaryStore(database)
    agent_task_store = AgentTaskStore(database)
    agent_task_store.recover_interrupted()
    approval_service = ApprovalStore(database)

    agent_service = AgentRegistry(config.agents.values())
    model_service = ProviderManager(config, provider_factory)
    tool_service = build_tool_registry(config)
    memory_service = MemoryContextLoader(config, memory_store)
    intent_service = IntentService()
    request_task_service = RequestTaskService()
    agent_inbox = AgentInbox(request_task_service)
    turn_executor = TurnExecutor(
        config,
        session_service,
        run_service,
        memory_store,
        summary_service,
        tool_service,
    )
    multi_runner = partial(
        execute_multi_run,
        config,
        session_service,
        run_service,
        memory_store,
        summary_service,
        agent_task_store,
        agent_service,
        provider_factory=lambda _config, name=None, model=None: model_service.get(
            name,
            model=model,
        ),
        turn_executor=turn_executor,
    )
    conversation_service = ConversationService(
        config,
        agent_service,
        intent_service,
        model_service,
        agent_inbox,
        turn_executor,
        multi_runner=multi_runner,
    )


initialize_dependencies()
