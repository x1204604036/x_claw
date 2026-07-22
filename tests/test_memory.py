import tempfile
import unittest
from pathlib import Path

from x_claw.cli import _execute_turn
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


class MemoryExtractorTest(unittest.TestCase):
    def test_extracts_explicit_identity_and_preference(self) -> None:
        results = RuleBasedMemoryExtractor().extract(
            "我叫小林，我更喜欢使用 Python 开发 Agent。"
        )

        self.assertEqual([item.kind for item in results], ["identity", "preference"])
        self.assertEqual(results[0].content, "用户姓名是 小林")
        self.assertIn("Python", results[1].content)

    def test_does_not_extract_sensitive_statement(self) -> None:
        results = RuleBasedMemoryExtractor().extract("我的 API Key 是 abc，我喜欢 Python")

        self.assertEqual(results, [])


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


if __name__ == "__main__":
    unittest.main()

