import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from x_claw.cli import _execute_turn
from x_claw.agents import AgentSpec
from x_claw.config import AppConfig
from x_claw.core.models import Message, ModelResponse
from x_claw.memory import RuleBasedMemoryExtractor
from x_claw.providers.fake import FakeProvider
from x_claw.storage import (
    Database,
    MemoryStore,
    RunStore,
    SessionStore,
    SummaryStore,
)


class MemoryMigrationTest(unittest.TestCase):
    def test_existing_database_gains_memory_scope_columns(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "old.db"
            connection = sqlite3.connect(path)
            connection.executescript(
                """
                CREATE TABLE memory_candidates (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    run_id TEXT,
                    source_message_id INTEGER,
                    kind TEXT NOT NULL,
                    content TEXT NOT NULL,
                    normalized_content TEXT NOT NULL UNIQUE,
                    importance REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    reviewed_at TEXT
                );
                CREATE TABLE memories (
                    id TEXT PRIMARY KEY,
                    candidate_id TEXT UNIQUE,
                    kind TEXT NOT NULL,
                    content TEXT NOT NULL,
                    normalized_content TEXT NOT NULL UNIQUE,
                    importance REAL NOT NULL,
                    source_session_id TEXT,
                    source_run_id TEXT,
                    source_message_id INTEGER,
                    created_at TEXT NOT NULL,
                    last_used_at TEXT,
                    embedding_json TEXT,
                    embedding_model TEXT,
                    deleted_at TEXT
                );
                """
            )
            connection.close()

            database = Database(path)
            database.initialize()
            with database.connect() as current:
                candidate_columns = {
                    row["name"]
                    for row in current.execute(
                        "PRAGMA table_info(memory_candidates)"
                    )
                }
                memory_columns = {
                    row["name"]
                    for row in current.execute("PRAGMA table_info(memories)")
                }

            self.assertIn("scope", candidate_columns)
            self.assertIn("scope", memory_columns)


class MemoryExtractorTest(unittest.TestCase):
    def test_extracts_explicit_identity_and_preference(self) -> None:
        results = RuleBasedMemoryExtractor().extract(
            "我叫小林，我更喜欢使用 Python 开发 Agent。"
        )

        self.assertEqual([item.kind for item in results], ["identity", "preference"])
        self.assertEqual(results[0].content, "用户姓名是 小林")
        self.assertIn("Python", results[1].content)

    def test_does_not_extract_sensitive_statement(self) -> None:
        extractor = RuleBasedMemoryExtractor()
        results = extractor.extract("我的 API Key 是 abc，我喜欢 Python")

        self.assertEqual(results, [])
        self.assertEqual(
            extractor.extract_report("我的 API Key 是 abc，我喜欢 Python")
            .skipped[0]["reason"],
            "sensitive_content",
        )


class MemoryLifecycleTest(unittest.IsolatedAsyncioTestCase):
    async def test_candidate_requires_approval_then_is_recalled_in_new_session(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            config = AppConfig(workspace=workspace)
            database = Database(workspace / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            memories = MemoryStore(database)
            summaries = SummaryStore(database)
            profile_session = sessions.ensure("profile")
            new_session = sessions.ensure("new-project")
            provider = FakeProvider(
                [
                    ModelResponse(Message(role="assistant", content="我记下了。")),
                    ModelResponse(Message(role="assistant", content="建议使用 Python。")),
                ]
            )

            first = await _execute_turn(
                config,
                sessions,
                runs,
                provider,
                profile_session,
                "我更喜欢使用 Python 开发 Agent。",
                memory_store=memories,
                summary_store=summaries,
            )

            pending = memories.pending()
            self.assertEqual(len(pending), 1)
            self.assertEqual(memories.list(), [])
            approved = memories.approve(pending[0]["id"])

            second = await _execute_turn(
                config,
                sessions,
                runs,
                provider,
                new_session,
                "根据我的偏好推荐开发语言",
                memory_store=memories,
                summary_store=summaries,
            )

            self.assertEqual(second.answer, "建议使用 Python。")
            system_prompt = provider.requests[1][0].content or ""
            self.assertIn("<long_term_memory>", system_prompt)
            self.assertIn("Python", system_prompt)
            event_types = [event["event_type"] for event in runs.events(second.run_id)]
            self.assertIn("memory.search.completed", event_types)
            self.assertIn("memory.injected", event_types)

            forgotten = memories.forget(approved["id"])
            self.assertIsNotNone(forgotten["deleted_at"])
            self.assertEqual(memories.search("推荐开发语言"), [])
            self.assertEqual(runs.get(first.run_id)["status"], "completed")

    async def test_session_scope_is_recalled_only_inside_source_session(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            config = AppConfig(workspace=workspace)
            database = Database(workspace / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            memories = MemoryStore(database)
            summaries = SummaryStore(database)
            session_a = sessions.ensure("session-a")
            session_b = sessions.ensure("session-b")
            agent = AgentSpec(
                name="session-agent",
                description="Session memory agent",
                provider="fake",
                memory_scope="session",
            )
            provider = FakeProvider(
                [
                    ModelResponse(Message(role="assistant", content="已收到")),
                    ModelResponse(Message(role="assistant", content="同会话回答")),
                    ModelResponse(Message(role="assistant", content="跨会话回答")),
                ]
            )

            first = await _execute_turn(
                config,
                sessions,
                runs,
                provider,
                session_a,
                "我更喜欢使用 Rust 开发系统工具。",
                memory_store=memories,
                summary_store=summaries,
                agent_spec=agent,
            )
            candidate = memories.pending(
                scope="session",
                session_id=session_a,
            )[0]
            self.assertEqual(candidate["scope"], "session")
            memories.approve(candidate["id"])

            same_session = await _execute_turn(
                config,
                sessions,
                runs,
                provider,
                session_a,
                "根据我的偏好推荐语言",
                memory_store=memories,
                summary_store=summaries,
                agent_spec=agent,
            )
            await _execute_turn(
                config,
                sessions,
                runs,
                provider,
                session_b,
                "根据我的偏好推荐语言",
                memory_store=memories,
                summary_store=summaries,
                agent_spec=agent,
            )

            self.assertIn("Rust", provider.requests[1][0].content or "")
            self.assertNotIn("<long_term_memory>", provider.requests[2][0].content or "")
            started = next(
                event
                for event in runs.events(same_session.run_id)
                if event["event_type"] == "memory.search.started"
            )
            self.assertEqual(started["payload"]["scope"], "session")
            self.assertEqual(started["payload"]["session_id"], session_a)
            self.assertEqual(runs.get(first.run_id)["status"], "completed")

    async def test_none_scope_neither_searches_nor_extracts(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            config = AppConfig(workspace=workspace)
            database = Database(workspace / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            memories = MemoryStore(database)
            session_id = sessions.ensure("no-memory")
            provider = FakeProvider(
                [ModelResponse(Message(role="assistant", content="好的"))]
            )
            agent = AgentSpec(
                name="stateless",
                description="No memory",
                provider="fake",
                memory_scope="none",
            )

            result = await _execute_turn(
                config,
                sessions,
                runs,
                provider,
                session_id,
                "我更喜欢使用 Go。",
                memory_store=memories,
                agent_spec=agent,
            )

            self.assertEqual(memories.pending(), [])
            events = runs.events(result.run_id)
            search = next(
                item
                for item in events
                if item["event_type"] == "memory.search.started"
            )
            self.assertFalse(search["payload"]["enabled"])
            self.assertEqual(search["payload"]["scope"], "none")
            self.assertNotIn(
                "memory.extraction.started",
                [item["event_type"] for item in events],
            )

    async def test_trimmed_history_creates_and_injects_summary(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            config = AppConfig(
                workspace=workspace,
                max_context_messages=2,
                max_context_tokens=10000,
            )
            database = Database(workspace / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            summaries = SummaryStore(database)
            session_id = sessions.ensure("long-chat")
            sessions.append_message(
                session_id,
                Message(role="user", content="第一轮的重要背景"),
                run_id=None,
                step=None,
            )
            sessions.append_message(
                session_id,
                Message(role="assistant", content="第一轮回答"),
                run_id=None,
                step=None,
            )
            sessions.append_message(
                session_id,
                Message(role="user", content="第二轮"),
                run_id=None,
                step=None,
            )
            sessions.append_message(
                session_id,
                Message(role="assistant", content="第二轮回答"),
                run_id=None,
                step=None,
            )
            provider = FakeProvider(
                [ModelResponse(Message(role="assistant", content="第三轮回答"))]
            )

            result = await _execute_turn(
                config,
                sessions,
                runs,
                provider,
                session_id,
                "第三轮",
                summary_store=summaries,
            )

            summary = summaries.get(session_id)
            self.assertIsNotNone(summary)
            self.assertIn("第一轮的重要背景", summary["content"])
            self.assertIn("<session_summary>", provider.requests[0][0].content or "")
            event_types = [event["event_type"] for event in runs.events(result.run_id)]
            self.assertIn("summary.started", event_types)
            self.assertIn("summary.completed", event_types)
            self.assertIn("summary.injected", event_types)


class HybridMemorySearchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temporary.name) / "x_claw.db")
        self.database.initialize()
        self.sessions = SessionStore(self.database)
        self.runs = RunStore(self.database)
        self.session_id = self.sessions.ensure("memory-ranking")
        self.run_id = self.runs.start(self.session_id, "fake", "fake")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def add(self, store: MemoryStore, content: str, importance: float) -> dict:
        candidate = store.add_candidate(
            session_id=self.session_id,
            run_id=self.run_id,
            source_message_id=None,
            kind="preference",
            content=content,
            importance=importance,
        )
        return store.approve(candidate["id"])

    def test_embedding_is_persisted_and_scores_are_explainable(self) -> None:
        store = MemoryStore(self.database)
        memory = self.add(store, "用户偏好使用 Python 开发 Agent", 0.8)

        with self.database.connect() as connection:
            stored = dict(
                connection.execute(
                    "SELECT * FROM memories WHERE id = ?",
                    (memory["id"],),
                ).fetchone()
            )
        self.assertIn("feature-hash-v1", stored["embedding_model"])
        self.assertTrue(stored["embedding_json"])
        result = store.search("推荐 Python Agent 开发语言")[0]
        expected = (
            0.35 * result.keyword_score
            + 0.35 * result.vector_score
            + 0.20 * result.importance_score
            + 0.10 * result.recency_score
        )
        self.assertAlmostEqual(result.score, expected, places=3)
        self.assertGreater(result.vector_score, 0)
        with self.database.connect() as connection:
            connection.execute(
                """
                UPDATE memories
                SET embedding_json = NULL, embedding_model = NULL
                WHERE id = ?
                """,
                (memory["id"],),
            )
        store.search("Python")
        with self.database.connect() as connection:
            backfilled = connection.execute(
                "SELECT embedding_model FROM memories WHERE id = ?",
                (memory["id"],),
            ).fetchone()
        self.assertIn("feature-hash-v1", backfilled["embedding_model"])

    def test_relevance_beats_unrelated_high_importance_memory(self) -> None:
        store = MemoryStore(self.database)
        relevant = self.add(store, "用户使用 Python 编写 Agent", 0.3)
        self.add(store, "用户喜欢周末烘焙面包", 1.0)

        results = store.search("Python Agent 开发", limit=2)
        self.assertEqual(results[0].id, relevant["id"])
        self.assertEqual(len(results), 1)

    def test_importance_can_break_relevance_tie(self) -> None:
        store = MemoryStore(
            self.database,
            keyword_weight=0,
            vector_weight=0,
            importance_weight=1,
            recency_weight=0,
            min_score=0,
        )
        self.add(store, "用户偏好 Python 项目甲", 0.2)
        high = self.add(store, "用户偏好 Python 项目乙", 0.9)

        self.assertEqual(store.search("Python", limit=2)[0].id, high["id"])

    def test_recency_decay_prefers_recent_memory(self) -> None:
        store = MemoryStore(
            self.database,
            keyword_weight=0,
            vector_weight=0,
            importance_weight=0,
            recency_weight=1,
            recency_half_life_days=30,
            min_score=0,
        )
        old = self.add(store, "用户偏好 Python 旧项目", 0.8)
        recent = self.add(store, "用户偏好 Python 新项目", 0.8)
        old_time = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat()
        with self.database.connect() as connection:
            connection.execute(
                "UPDATE memories SET created_at = ? WHERE id = ?",
                (old_time, old["id"]),
            )

        results = store.search("Python", limit=2)
        self.assertEqual(results[0].id, recent["id"])
        self.assertGreater(results[0].recency_score, results[1].recency_score)

    def test_session_candidates_are_isolated_and_can_repeat_between_sessions(self) -> None:
        store = MemoryStore(self.database)
        other_session = self.sessions.ensure("other-memory-session")
        other_run = self.runs.start(other_session, "fake", "fake")
        first = store.add_candidate(
            session_id=self.session_id,
            run_id=self.run_id,
            source_message_id=None,
            kind="preference",
            content="用户偏好使用 Python",
            importance=0.8,
            scope="session",
        )
        second = store.add_candidate(
            session_id=other_session,
            run_id=other_run,
            source_message_id=None,
            kind="preference",
            content="用户偏好使用 Python",
            importance=0.8,
            scope="session",
        )
        first_memory = store.approve(first["id"])
        store.approve(second["id"])

        results = store.search(
            "Python",
            scope="session",
            session_id=self.session_id,
        )
        self.assertEqual([item.id for item in results], [first_memory["id"]])
        self.assertEqual(store.search("Python", scope="shared"), [])


if __name__ == "__main__":
    unittest.main()
