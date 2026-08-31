import asyncio
import unittest

from x_claw.application.inbox import AgentInbox
from x_claw.application.request_tasks import RequestTaskService


class AgentInboxTest(unittest.IsolatedAsyncioTestCase):
    async def test_messages_are_consumed_once_and_isolated_by_session(self) -> None:
        inbox = AgentInbox(RequestTaskService())

        inbox.followup("session-a", "next question")
        inbox.steer("session-a", "change direction")
        inbox.followup("session-b", "other session")

        self.assertEqual(inbox.consume_followups("session-a"), ("next question",))
        self.assertEqual(inbox.consume_followups("session-a"), ())
        self.assertEqual(inbox.consume_steers("session-a"), ("change direction",))
        self.assertEqual(inbox.consume_followups("session-b"), ("other session",))

    async def test_cancel_keeps_the_reason_and_cancels_running_request(self) -> None:
        tasks = RequestTaskService()
        inbox = AgentInbox(tasks)
        task = tasks.create("request-1", asyncio.sleep(60))

        cancelled = inbox.cancel("request-1", "用户改变了需求")
        await asyncio.sleep(0)

        self.assertTrue(cancelled)
        self.assertTrue(task.cancelled())
        self.assertEqual(inbox.cancel_reason("request-1"), "用户改变了需求")
        self.assertEqual(
            inbox.consume_cancel_reason("request-1"),
            "用户改变了需求",
        )
        self.assertIsNone(inbox.consume_cancel_reason("request-1"))


if __name__ == "__main__":
    unittest.main()
