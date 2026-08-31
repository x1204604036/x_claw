import tempfile
import unittest
from pathlib import Path

from x_claw.application import execute_turn
from x_claw.config import AppConfig
from x_claw.core.models import Message, ModelResponse
from x_claw.providers.fake import FakeProvider
from x_claw.storage import Database, RunStore, SessionStore


class MultiTurnTest(unittest.IsolatedAsyncioTestCase):
    async def test_second_turn_receives_first_turn_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            workspace = Path(temp_dir)
            config = AppConfig(workspace=workspace)
            database = Database(workspace / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            session_id = sessions.ensure("demo")
            provider = FakeProvider(
                [
                    ModelResponse(Message(role="assistant", content="你好，小林。")),
                    ModelResponse(Message(role="assistant", content="你叫小林。")),
                ]
            )

            await execute_turn(config, sessions, runs, provider, session_id, "我叫小林")
            second = await execute_turn(
                config,
                sessions,
                runs,
                provider,
                session_id,
                "我叫什么？",
            )

            self.assertEqual(second.answer, "你叫小林。")
            second_request = provider.requests[1]
            conversation = [(message.role, message.content) for message in second_request]
            self.assertIn(("user", "我叫小林"), conversation)
            self.assertIn(("assistant", "你好，小林。"), conversation)
            self.assertEqual(conversation[-1], ("user", "我叫什么？"))
            self.assertEqual(len(sessions.get_messages(session_id)), 4)

if __name__ == "__main__":
    unittest.main()
