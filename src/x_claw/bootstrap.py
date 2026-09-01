"""Explicit composition root for the x_claw application."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .agents import AgentRegistry
from .application.context import MemoryContextLoader
from .application.conversation import ConversationService
from .application.inbox import AgentInbox
from .application.routing import RoutingService
from .application.multi_agent import MultiAgentDependencies, MultiAgentExecutor
from .application.request_tasks import RequestTaskService
from .application.turn import TurnExecutor
from .config import AppConfig
from .observability import configure_logging
from .providers import ProviderManager, create_provider
from .retrieval import (
    FeatureHashEmbedder,
    KnowledgeIndexer,
    KnowledgeRepository,
    KnowledgeRetriever,
    TextSplitter,
)
from .storage import (
    AgentTaskStore,
    ApprovalStore,
    Database,
    MemoryStore,
    RunStore,
    SessionStore,
    SummaryStore,
    create_memory_store,
)
from .tools import ToolRegistry, build_tool_registry


@dataclass(frozen=True, slots=True)
class ApplicationServices:
    """Long-lived services assembled once by an application entry point."""

    config: AppConfig
    database: Database
    sessions: SessionStore
    runs: RunStore
    memories: MemoryStore
    knowledge_repository: KnowledgeRepository
    knowledge_indexer: KnowledgeIndexer
    knowledge_retriever: KnowledgeRetriever
    summaries: SummaryStore
    agent_tasks: AgentTaskStore
    approvals: ApprovalStore
    agents: AgentRegistry
    models: ProviderManager
    tools: ToolRegistry
    memory_context: MemoryContextLoader
    routing: RoutingService
    request_tasks: RequestTaskService
    inbox: AgentInbox
    turn_executor: TurnExecutor
    multi_agent_executor: MultiAgentExecutor
    conversations: ConversationService


def build_application(
    config_path: str | Path | None = None,
    *,
    provider_factory=create_provider,
) -> ApplicationServices:
    """Build one explicit and isolated application dependency graph."""
    config = AppConfig.load(config_path)
    configure_logging(config.workspace / "logs")

    database = Database(config.workspace / "x_claw.db")
    database.initialize()
    sessions = SessionStore(database)
    runs = RunStore(database)
    runs.recover_interrupted()
    memories = create_memory_store(config, database)
    knowledge_repository = KnowledgeRepository(database)
    knowledge_embedder = FeatureHashEmbedder(
        config.retrieval.embedding_dimensions
    )
    knowledge_indexer = KnowledgeIndexer(
        knowledge_repository,
        TextSplitter(
            config.retrieval.chunk_size,
            config.retrieval.chunk_overlap,
        ),
        knowledge_embedder,
    )
    knowledge_retriever = KnowledgeRetriever(
        knowledge_repository,
        knowledge_embedder,
        config.retrieval,
    )
    summaries = SummaryStore(database)
    agent_tasks = AgentTaskStore(database)
    agent_tasks.recover_interrupted()
    approvals = ApprovalStore(database)

    agents = AgentRegistry(config.agents.values())
    models = ProviderManager(config, provider_factory)
    tools = build_tool_registry(
        config,
        knowledge_retriever=knowledge_retriever,
    )
    memory_context = MemoryContextLoader(config, memories)
    routing = RoutingService()
    request_tasks = RequestTaskService()
    inbox = AgentInbox(request_tasks)
    turn_executor = TurnExecutor(
        config,
        sessions,
        runs,
        memories,
        summaries,
        tools,
    )
    multi_agent_executor = MultiAgentExecutor(
        MultiAgentDependencies(
            config=config,
            sessions=sessions,
            runs=runs,
            tasks=agent_tasks,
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
    return ApplicationServices(
        config=config,
        database=database,
        sessions=sessions,
        runs=runs,
        memories=memories,
        knowledge_repository=knowledge_repository,
        knowledge_indexer=knowledge_indexer,
        knowledge_retriever=knowledge_retriever,
        summaries=summaries,
        agent_tasks=agent_tasks,
        approvals=approvals,
        agents=agents,
        models=models,
        tools=tools,
        memory_context=memory_context,
        routing=routing,
        request_tasks=request_tasks,
        inbox=inbox,
        turn_executor=turn_executor,
        multi_agent_executor=multi_agent_executor,
        conversations=conversations,
    )
