import asyncio
import sqlite3
from contextlib import closing
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path

from tests.config.loader import load_test_settings
from x_claw.agent.react import Agent
from x_claw.context.builder import ContextBuilder
from x_claw.memory.service import SessionService
from x_claw.memory.store import SessionStore
from x_claw.tools.files import FileTools


async def check_service() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        base = load_test_settings({})
        model = replace(base.models["ollama"], context_window_tokens=2500, max_output_tokens=200)
        settings = replace(base, models={**base.models, "ollama": model}, database=root / "sessions.db", tool_root=root / "tools")
        store = SessionStore(settings.database)
        await store.initialize()
        class FakeModels:
            def __init__(self):
                self.summary_calls = 0
                self.main_messages = []
                self.fail_summary = False
                self.active = 0
                self.max_active = 0
            async def chat(self, name, messages, tools=None):
                if not tools:
                    self.summary_calls += 1
                    assert "不要编造事实" in messages[0]["content"]
                    assert "用户: topic" in messages[1]["content"]
                    if self.fail_summary:
                        raise RuntimeError("summary unavailable")
                    return {"role": "assistant", "content": "Older topic summary"}
                self.main_messages.append(messages)
                self.active += 1
                self.max_active = max(self.max_active, self.active)
                try:
                    await asyncio.sleep(0.01)
                    return {"role": "assistant", "content": "finished"}
                finally:
                    self.active -= 1
        models = FakeModels()
        context = ContextBuilder(settings)
        service = SessionService(store, context, Agent(models, FileTools(settings.tool_root), 3, 5), models, settings)
        sid = (await store.create_session())["session_id"]
        for _ in range(4):
            key = str(uuid.uuid4())
            req = await store.begin_request(sid, key)
            await store.complete(sid, req["id"], key, "topic " + "x" * 120, "ollama", {"content": "y" * 120, "steps": 1, "tool_calls": []})
        with closing(sqlite3.connect(settings.database)) as db, db:
            db.execute("UPDATE sessions SET last_active_at=0 WHERE id=?", (sid,))
        before = (await store.get_session(sid))["last_active_at"]
        result = await service.chat(sid, str(uuid.uuid4()), "ollama", "topic")
        assert result["content"] == "finished"
        assert (await store.get_session(sid))["last_active_at"] > before
        assert models.summary_calls == 1
        source = (await store.turns(sid))[:2]
        await service._summary(sid, "manual-check", "ollama", source)
        count = models.summary_calls
        await service._summary(sid, "manual-check", "ollama", source)
        assert models.summary_calls == count
        changed = [dict(item) for item in source]
        changed[0]["assistant_text"] += " updated"
        await service._summary(sid, "manual-check", "ollama", changed)
        assert models.summary_calls == count + 1
        models.fail_summary = True
        changed[0]["assistant_text"] += " again"
        assert await service._summary(sid, "manual-check", "ollama", changed) is None
        models.fail_summary = False
        assert (await store.turns(sid))[-1]["assistant_text"] == "finished"
        with closing(sqlite3.connect(settings.database)) as db, db:
            assert db.execute("SELECT count(*) FROM trace_events WHERE session_id=?", (sid,)).fetchone()[0] > 0
        with closing(sqlite3.connect(settings.database)) as db, db:
            db.execute("UPDATE sessions SET last_active_at=0 WHERE id=?", (sid,))
        await service.chat(sid, str(uuid.uuid4()), "ollama", "unrelated")
        assert len(models.main_messages[-1]) == 2
        await asyncio.gather(
            service.chat(sid, str(uuid.uuid4()), "ollama", "first parallel"),
            service.chat(sid, str(uuid.uuid4()), "ollama", "second parallel"),
        )
        assert models.max_active == 1
    print("service/summary: ok")


if __name__ == "__main__":
    asyncio.run(check_service())
