import asyncio
import tempfile
import unittest
from pathlib import Path

from x_claw.storage import ApprovalNotPending, ApprovalStore, Database, RunStore, SessionStore


class ApprovalStoreTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        database = Database(Path(self.temporary.name) / "x_claw.db")
        database.initialize()
        sessions = SessionStore(database)
        runs = RunStore(database)
        self.session_id = sessions.ensure("approval-session")
        self.run_id = runs.start(self.session_id, "fake", "fake")
        self.store = ApprovalStore(database)

    async def asyncTearDown(self) -> None:
        self.temporary.cleanup()

    def create(self, timeout_seconds: float = 1) -> dict:
        return self.store.create(
            request_id="request",
            session_id=self.session_id,
            run_id=self.run_id,
            tool_call_id="call-1",
            tool_name="write_file",
            arguments={"path": "notes.txt", "content": "hello"},
            timeout_seconds=timeout_seconds,
        )

    async def test_approval_resolves_waiter_and_rejects_duplicate_decision(self) -> None:
        approval = self.create()
        waiting = asyncio.create_task(self.store.wait(approval["id"], 1))
        await asyncio.sleep(0)
        decided = self.store.approve(approval["id"])

        self.assertTrue(await waiting)
        self.assertEqual(decided["status"], "approved")
        with self.assertRaises(ApprovalNotPending):
            self.store.reject(approval["id"])

    async def test_approval_expires(self) -> None:
        approval = self.create(timeout_seconds=0.01)

        self.assertFalse(await self.store.wait(approval["id"], 0.01))
        self.assertEqual(self.store.get(approval["id"])["status"], "expired")


if __name__ == "__main__":
    unittest.main()
