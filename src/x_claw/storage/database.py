from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from collections.abc import Iterator


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript(_SCHEMA)
            _ensure_column(connection, "runs", "parent_run_id", "TEXT")
            _ensure_column(connection, "runs", "root_run_id", "TEXT")
            _ensure_column(connection, "runs", "task_id", "TEXT")
            _ensure_column(connection, "runs", "agent_name", "TEXT")
            _ensure_column(connection, "runs", "request_id", "TEXT")
            _ensure_column(
                connection,
                "runs",
                "phase",
                "TEXT NOT NULL DEFAULT 'running'",
            )
            _ensure_column(connection, "memories", "embedding_json", "TEXT")
            _ensure_column(connection, "memories", "embedding_model", "TEXT")
            _ensure_column(
                connection,
                "memory_candidates",
                "scope",
                "TEXT NOT NULL DEFAULT 'shared'",
            )
            _ensure_column(
                connection,
                "memories",
                "scope",
                "TEXT NOT NULL DEFAULT 'shared'",
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_parent ON runs(parent_run_id)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_root ON runs(root_run_id)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_request ON runs(request_id)"
            )

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL,
    phase TEXT NOT NULL DEFAULT 'running',
    error TEXT,
    parent_run_id TEXT,
    root_run_id TEXT,
    task_id TEXT,
    agent_name TEXT,
    request_id TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    run_id TEXT REFERENCES runs(id),
    step INTEGER,
    role TEXT NOT NULL,
    content TEXT,
    tool_calls_json TEXT NOT NULL DEFAULT '[]',
    tool_call_id TEXT,
    name TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_session_id ON messages(session_id, id);

CREATE TABLE IF NOT EXISTS run_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(id),
    session_id TEXT NOT NULL REFERENCES sessions(id),
    step INTEGER,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_run_events_run_id ON run_events(run_id, id);

CREATE TABLE IF NOT EXISTS tool_approvals (
    id TEXT PRIMARY KEY,
    request_id TEXT,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    run_id TEXT NOT NULL REFERENCES runs(id),
    tool_call_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    status TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    decided_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_tool_approvals_status
ON tool_approvals(status, requested_at);

CREATE TABLE IF NOT EXISTS agent_tasks (
    id TEXT PRIMARY KEY,
    root_run_id TEXT NOT NULL REFERENCES runs(id),
    parent_run_id TEXT NOT NULL REFERENCES runs(id),
    assigned_agent TEXT NOT NULL,
    objective TEXT NOT NULL,
    expected_output TEXT NOT NULL,
    status TEXT NOT NULL,
    child_run_id TEXT REFERENCES runs(id),
    result_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    ended_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_agent_tasks_root ON agent_tasks(root_run_id, created_at);

CREATE TABLE IF NOT EXISTS session_summaries (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id),
    content TEXT NOT NULL,
    covered_message_id INTEGER NOT NULL,
    method TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_candidates (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id),
    run_id TEXT REFERENCES runs(id),
    source_message_id INTEGER REFERENCES messages(id),
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    normalized_content TEXT NOT NULL UNIQUE,
    importance REAL NOT NULL,
    scope TEXT NOT NULL DEFAULT 'shared',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    reviewed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_memory_candidates_status
ON memory_candidates(status, created_at);

CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    candidate_id TEXT UNIQUE REFERENCES memory_candidates(id),
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    normalized_content TEXT NOT NULL UNIQUE,
    importance REAL NOT NULL,
    scope TEXT NOT NULL DEFAULT 'shared',
    source_session_id TEXT REFERENCES sessions(id),
    source_run_id TEXT REFERENCES runs(id),
    source_message_id INTEGER REFERENCES messages(id),
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    embedding_json TEXT,
    embedding_model TEXT,
    deleted_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_memories_active ON memories(deleted_at, kind);

CREATE TABLE IF NOT EXISTS memory_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id TEXT NOT NULL REFERENCES memories(id),
    run_id TEXT REFERENCES runs(id),
    query TEXT NOT NULL,
    score REAL NOT NULL,
    used_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_documents (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    source_uri TEXT NOT NULL UNIQUE,
    content_hash TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    content TEXT NOT NULL,
    embedding_json TEXT NOT NULL,
    embedding_model TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(document_id, ordinal)
);

CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_document
ON knowledge_chunks(document_id, ordinal);

CREATE TABLE IF NOT EXISTS knowledge_queries (
    id TEXT PRIMARY KEY,
    query TEXT NOT NULL,
    results_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def _ensure_column(
    connection: sqlite3.Connection,
    table: str,
    column: str,
    definition: str,
) -> None:
    columns = {
        row["name"] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if column not in columns:
        connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
