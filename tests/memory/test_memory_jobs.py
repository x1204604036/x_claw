"""Outbox atomicity, restart leases, idempotency and concurrent user edits."""
import asyncio
import json
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path

from tests.config.loader import load_test_settings
from x_claw.agent.react import Agent
from x_claw.context.builder import ContextBuilder
from x_claw.memory.jobs import MemoryJobStore
from x_claw.memory.long_term import LongTermMemoryStore
from x_claw.memory.service import SessionService
from x_claw.memory.store import SessionStore
from x_claw.memory.worker import MemoryWorker
from x_claw.tools.files import FileTools


async def check_memory_jobs():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = load_test_settings({})
        store, memories = SessionStore(root / "db.sqlite"), LongTermMemoryStore(root / "db.sqlite")
        await store.initialize()
        await memories.initialize()
        started, release = asyncio.Event(), asyncio.Event()
        class Models:
            async def chat(self, model, messages, tools=None, **options):
                if tools:
                    return {"content": "好的"}
                started.set()
                await release.wait()
                return {"content": json.dumps({"memories": [{"category": "preference", "key": "颜色", "content": "我喜欢蓝色", "evidence": "我喜欢蓝色"}]}, ensure_ascii=False)}
        service = SessionService(store, ContextBuilder(settings), Agent(Models(), FileTools(root / "tools"), 2, 10), Models(), settings, memories=memories)
        sid = (await service.create())["session_id"]
        message_id = str(uuid.uuid4())
        reply = await asyncio.wait_for(service.chat(sid, message_id, "ollama", "我喜欢蓝色"), 3)
        assert not started.is_set()  # Ordinary answer does not wait for or call the extractor.
        jobs = MemoryJobStore(memories)
        job_id = reply["memory_job_id"]
        assert (await jobs.get(job_id))["status"] == "pending"
        assert await service.chat(sid, message_id, "ollama", "我喜欢蓝色") == reply
        assert len(await jobs.recent()) == 1

        worker = asyncio.create_task(service.memory_worker.process_once())
        await asyncio.wait_for(started.wait(), 3)
        manual = await memories.upsert("local", "preference", "颜色", "我喜欢绿色")
        release.set()
        await worker
        assert (await memories.get("local", manual["id"]))["content"] == "我喜欢绿色"
        assert (await jobs.get(job_id))["result"]["protected"] == 1

        # Crash after claim: a new worker can recover the expired lease, but the old token cannot commit.
        second = await service.chat(sid, str(uuid.uuid4()), "ollama", "我喜欢蓝色")
        claimed = await jobs.claim(60)
        await memories._call(lambda db: db.execute("UPDATE memory_jobs SET lease_until=0 WHERE id=?", (claimed["id"],)))
        replacement = await MemoryJobStore(LongTermMemoryStore(memories.path)).claim(60)
        assert replacement["id"] == claimed["id"] and replacement["claim_token"] != claimed["claim_token"]
        assert await memories.apply_candidates("local", [], "turn", time.time(), job=claimed) == {"lease_lost": 1}
        await memories.apply_candidates("local", [], "turn", time.time(), job=replacement)
        assert (await jobs.get(second["memory_job_id"]))["status"] == "succeeded"

        third = await service.chat(sid, str(uuid.uuid4()), "ollama", "我喜欢蓝色")
        claimed = await jobs.claim(60)
        await jobs.fail(claimed, "test error")
        assert (await jobs.get(third["memory_job_id"]))["status"] == "pending"
        assert await jobs.claim(60) is None  # Backoff is honored.
        await memories._call(lambda db: db.execute("UPDATE memory_jobs SET available_at=0 WHERE id=?", (claimed["id"],)))
        restarted = MemoryWorker(memories, service.extractor, settings)
        assert await restarted.process_once()
        assert (await jobs.get(third["memory_job_id"]))["attempts"] == 2
        assert (await jobs.get(third["memory_job_id"]))["status"] == "succeeded"

        # Completion and enqueue roll back together if the outbox insert fails.
        request = await store.begin_request(sid, "rollback")
        await store._call(lambda db: db.execute("CREATE TRIGGER reject_job BEFORE INSERT ON memory_jobs BEGIN SELECT RAISE(ABORT,'test'); END"))
        before = len(await store.turns(sid))
        try:
            await store.complete(sid, request["id"], "rollback", "text", "ollama", {"content": "answer"}, memory_job=True)
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("outbox failure was not propagated")
        assert len(await store.turns(sid)) == before
        await store._call(lambda db: db.execute("DROP TRIGGER reject_job"))
        queued = await service.chat(sid, str(uuid.uuid4()), "ollama", "我喜欢蓝色")
        await service.delete(sid)
        assert await jobs.get(queued["memory_job_id"]) is None
    print("memory jobs: ok")


if __name__ == "__main__":
    asyncio.run(check_memory_jobs())
