"""Shared persistence instances for the running process."""

from dataclasses import dataclass

from ..runtime import RuntimeSettings, resolve_domain
from ..runtime.config import get_config
from .approvals import ApprovalStore
from .database import Database
from .memories import MemoryStore, create_memory_store
from .runs import RunStore
from .sessions import SessionStore
from .summaries import SummaryStore
from .tasks import AgentTaskStore


@dataclass(frozen=True, slots=True)
class StorageRuntime:
    database: Database
    sessions: SessionStore
    runs: RunStore
    memories: MemoryStore
    summaries: SummaryStore
    agent_tasks: AgentTaskStore
    approvals: ApprovalStore


def _build(settings: RuntimeSettings) -> StorageRuntime:
    config = get_config()
    database = Database(config.workspace / "x_claw.db")
    database.initialize()
    sessions = SessionStore(database)
    runs = RunStore(database)
    runs.recover_interrupted()
    agent_tasks = AgentTaskStore(database)
    agent_tasks.recover_interrupted()
    return StorageRuntime(
        database=database,
        sessions=sessions,
        runs=runs,
        memories=create_memory_store(config, database),
        summaries=SummaryStore(database),
        agent_tasks=agent_tasks,
        approvals=ApprovalStore(database),
    )


def get_runtime() -> StorageRuntime:
    return resolve_domain("storage", _build)
