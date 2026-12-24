"""Automatic learning needs independent evidence, validation and durable leases."""
import asyncio
import json
import tempfile
from dataclasses import replace
from pathlib import Path

from tests.config.loader import load_test_settings
from tests.skills.fixtures import listing_skill
from x_claw.memory.store import SessionStore
from x_claw.tools.files import FileTools


async def check_skill_learning():
    from x_claw.skills.store import SkillStore
    from x_claw.skills.worker import SkillWorker
    from x_claw.skills.jobs import SkillJobStore
    from x_claw.skills.learner import SkillLearner
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = load_test_settings({})
        sessions = SessionStore(root / "sessions.db")
        await sessions.initialize()
        skills, tools = SkillStore(sessions), FileTools(root / "tools")
        jobs = SkillJobStore(skills)
        async def record(index, *, failed=False, session_id=None):
            session_id = session_id or (await sessions.create_session())["session_id"]
            request = await sessions.begin_request(session_id, str(index))
            await sessions.complete(session_id, request["id"], str(index), f"列出目录 folder-{index} 的文件", "ollama", {
                "content": "文件列表", "steps": 2, "tool_calls": [{"name": "list_files", "arguments": {"path": f"folder-{index}"},
                    "result": '{"error":"missing"}' if failed else '{"files":["a.txt"]}', "status": "failed" if failed else "succeeded"}]}, skill_job=True)
            return request["id"], session_id

        class Models:
            reject = False
            forged = False
            before_review = None
            async def chat(self, model, messages, **options):
                data = json.loads(messages[1]["content"])
                if "holdout" not in data:
                    ids = [item["id"] for item in data["training_experiences"]]
                    if self.forged:
                        ids[0] = "not-an-experience"
                    return {"content": json.dumps({"skill": listing_skill(), "evidence_ids": ids})}
                assert data["holdout"]["id"] not in data["training_ids"], "validation example leaked into synthesis"
                if self.before_review:
                    await self.before_review()
                return {"content": json.dumps({"approved": not self.reject, "matches_holdout": True, "parameterized": True,
                    "no_new_permissions": True, "reason": "独立目录案例可使用相同参数化流程"})}
        models = Models()
        learner = SkillLearner(skills, tools, models, settings)
        worker = SkillWorker(skills, learner, settings)
        first, _ = await record(1)
        second, _ = await record(2)
        failed, _ = await record(99, failed=True)
        await worker.process_once(first)
        await worker.process_once(second)
        await worker.process_once(failed)
        assert await skills.list() == [], "learned from fewer than three valid requests"
        third, _ = await record(3)
        await worker.process_once(third)
        learned = (await skills.list())[0]
        assert learned["status"] == "active" and not learned["manual"]
        assert set(learned["source_ids"]) == {first, second, third}
        assert learned["validation"]["holdout_id"] == third
        assert (await jobs.get(third))["status"] == "succeeded"
        assert not await worker.process_once(third), "completed job replayed"
        repeated, _ = await record('repeat')
        await worker.process_once(repeated)
        assert (await jobs.get(repeated))["result"]["outcome"] == "unchanged", "unchanged skill was announced as newly learned"
        assert (await skills.get(learned["id"]))["version"] == 1

        # Explicit deletion prevents a newly queued proposal from rebuilding the skill.
        await skills.delete(learned["id"])
        fourth, _ = await record(4)
        await worker.process_once(fourth)
        assert await skills.list() == []
        # Rejected independent validation keeps a candidate visible but not enabled.
        await skills._call(lambda db: db.execute("DELETE FROM skills"))
        models.reject = True
        fifth, _ = await record(5)
        await worker.process_once(fifth)
        assert (await skills.list())[0]["status"] == "candidate"
        assert not (await skills.list())[0]["validation"]["approved"]
        await skills._call(lambda db: db.execute("DELETE FROM skills"))
        models.reject = False
        models.forged = True
        sixth, _ = await record(6)
        await worker.process_once(sixth)
        assert await skills.list() == [], "fabricated evidence accepted"
        models.forged = False

        # A manual edit occurring while validation awaits the model must win.
        seventh, _ = await record(7)
        async def manual_edit():
            await skills.save({**listing_skill(), "fallback": "手动维护版本"}, status="disabled", manual=True)
        models.before_review = manual_edit
        await worker.process_once(seventh)
        current = (await skills.list())[0]
        assert current["manual"] and current["status"] == "disabled" and current["definition"]["fallback"] == "手动维护版本"
        models.before_review = None

        # A reclaimed lease invalidates the first claimant.
        eighth, sid = await record(8)
        claim = await jobs.claim(30, eighth)
        await skills._call(lambda db: db.execute("UPDATE skill_jobs SET lease_until=0 WHERE id=?", (eighth,)))
        reclaimed = await jobs.claim(30, eighth)
        assert reclaimed["claim_token"] != claim["claim_token"]
        assert not await jobs.finish(claim, {"outcome": "stale"})
        assert await jobs.finish(reclaimed, {"outcome": "ok"})
        # Deleting the source session cancels an in-flight proposal.
        ninth, sid = await record(9)
        claim = await jobs.claim(30, ninth)
        await sessions.delete_session(sid)
        assert await jobs.get(ninth) is None
        assert not await jobs.finish(claim, {"outcome": "stale"})

        # A model outage is retryable and never damages existing skills.
        class BrokenModels:
            async def chat(self, *args, **kwargs):
                raise RuntimeError("unavailable")
        tenth, _ = await record(10)
        broken = SkillWorker(skills, SkillLearner(skills, tools, BrokenModels(), settings), settings)
        await broken.process_once(tenth)
        job = await jobs.get(tenth)
        assert job["status"] == "pending" and job["attempts"] == 1 and job["error"]
        for _ in range(2):
            await skills._call(lambda db: db.execute("UPDATE skill_jobs SET available_at=0 WHERE id=?", (tenth,)))
            await broken.process_once(tenth)
        assert (await jobs.get(tenth))["status"] == "failed"
    print("skills/learning: ok")


if __name__ == "__main__":
    asyncio.run(check_skill_learning())
