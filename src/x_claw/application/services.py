from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..agents.registry import AgentRegistry
    from ..config import AppConfig
    from ..providers.manager import ProviderManager
    from ..retrieval.indexing import KnowledgeIndexer
    from ..retrieval.query import KnowledgeRetriever
    from ..retrieval.repository import KnowledgeRepository
    from ..storage.approvals import ApprovalStore
    from ..storage.database import Database
    from ..storage.memories import MemoryStore
    from ..storage.runs import RunStore
    from ..storage.sessions import SessionStore
    from ..storage.summaries import SummaryStore
    from ..storage.tasks import AgentTaskStore
    from ..tools.registry import ToolRegistry
    from .context import MemoryContextLoader
    from .conversation import ConversationService
    from .inbox import AgentInbox
    from .multi_agent import MultiAgentExecutor
    from .request_tasks import RequestTaskService
    from .routing import RoutingService
    from .turn import TurnExecutor

@dataclass(frozen=True, slots=True)
class ApplicationServices:
    config: AppConfig
    database: Database
    sessions: SessionStore
    runs: RunStore
    memories: MemoryStore
    summaries: SummaryStore
    agent_tasks: AgentTaskStore
    approvals: ApprovalStore
    agents: AgentRegistry
    models: ProviderManager
    knowledge_repository: KnowledgeRepository
    knowledge_indexer: KnowledgeIndexer
    knowledge_retriever: KnowledgeRetriever
    tools: ToolRegistry
    routing: RoutingService
    request_tasks: RequestTaskService
    inbox: AgentInbox
    turn_executor: TurnExecutor
    multi_agent_executor: MultiAgentExecutor
    conversations: ConversationService
    memory_context: MemoryContextLoader


config: AppConfig
database: Database
sessions: SessionStore
runs: RunStore
memories: MemoryStore
summaries: SummaryStore
agent_tasks: AgentTaskStore
approvals: ApprovalStore
agents: AgentRegistry
models: ProviderManager
knowledge_repository: KnowledgeRepository
knowledge_indexer: KnowledgeIndexer
knowledge_retriever: KnowledgeRetriever
tools: ToolRegistry
routing: RoutingService
request_tasks: RequestTaskService
inbox: AgentInbox
turn_executor: TurnExecutor
multi_agent_executor: MultiAgentExecutor
conversations: ConversationService
memory_context: MemoryContextLoader
