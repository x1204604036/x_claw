from __future__ import annotations

from pathlib import Path

from ..agents.registry import AgentRegistry
from ..application.context import MemoryContextLoader
from ..config import AppConfig
from ..observability import configure_logging
from ..providers.manager import ProviderManager
from ..retrieval.embedding import FeatureHashEmbedder
from ..retrieval.indexing import KnowledgeIndexer
from ..retrieval.query import KnowledgeRetriever
from ..retrieval.repository import KnowledgeRepository
from ..retrieval.splitter import TextSplitter
from ..storage.approvals import ApprovalStore
from ..storage.database import Database
from ..storage.memories import create_memory_store
from ..storage.runs import RunStore
from ..storage.sessions import SessionStore
from ..storage.summaries import SummaryStore
from ..storage.tasks import AgentTaskStore
from ..tools.factory import build_tool_registry
from .conversation import ConversationService
from .inbox import AgentInbox
from .multi_agent import MultiAgentDependencies, MultiAgentExecutor
from .request_tasks import RequestTaskService
from .routing import RoutingService
from .turn import TurnExecutor

config: AppConfig
database: Database
sessions: SessionStore
runs: RunStore
memories: object
summaries: SummaryStore
agent_tasks: AgentTaskStore
approvals: ApprovalStore
agents: AgentRegistry
models: ProviderManager
knowledge_repository: KnowledgeRepository
knowledge_indexer: KnowledgeIndexer
knowledge_retriever: KnowledgeRetriever
tools: object
routing: RoutingService
request_tasks: RequestTaskService
inbox: AgentInbox
turn_executor: TurnExecutor
multi_agent_executor: MultiAgentExecutor
conversations: ConversationService
memory_context: MemoryContextLoader


def build_services(
    config_path: str | Path | None = None,
):
    config = AppConfig.load(config_path)
    configure_logging(config.workspace / "logs")
    database = Database(config.workspace / "x_claw.db")
    database.initialize()
    sessions = SessionStore(database)
    runs = RunStore(database)
    runs.recover_interrupted()
    agent_tasks = AgentTaskStore(database)
    agent_tasks.recover_interrupted()
    memories = create_memory_store(config, database)
    summaries = SummaryStore(database)
    approvals = ApprovalStore(database)
    agents = AgentRegistry(config.agents.values())
    models = ProviderManager(config)
    repository = KnowledgeRepository(database)
    embedder = FeatureHashEmbedder(config.retrieval.embedding_dimensions)
    indexer = KnowledgeIndexer(
        repository,
        TextSplitter(config.retrieval.chunk_size, config.retrieval.chunk_overlap),
        embedder,
    )
    retriever = KnowledgeRetriever(repository, embedder, config.retrieval)
    tools = build_tool_registry(config, knowledge_retriever=retriever)
    routing = RoutingService()
    request_tasks = RequestTaskService()
    inbox = AgentInbox(request_tasks)
    turn_executor = TurnExecutor(config, sessions, runs, memories, summaries, tools)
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
    return (
        config, database, sessions, runs, memories, summaries, agent_tasks, approvals,
        agents, models, repository, indexer, retriever, tools, routing, request_tasks,
        inbox, turn_executor, multi_agent_executor, conversations,
        MemoryContextLoader(config, memories),
    )


def initialize(config_path: str | Path | None = None) -> None:
    global config, database, sessions, runs, memories, summaries, agent_tasks, approvals
    global agents, models, knowledge_repository, knowledge_indexer, knowledge_retriever
    global tools, routing, request_tasks, inbox, turn_executor, multi_agent_executor
    global conversations, memory_context
    (
        config, database, sessions, runs, memories, summaries, agent_tasks, approvals,
        agents, models, knowledge_repository, knowledge_indexer, knowledge_retriever,
        tools, routing, request_tasks, inbox, turn_executor, multi_agent_executor,
        conversations, memory_context,
    ) = build_services(config_path)
