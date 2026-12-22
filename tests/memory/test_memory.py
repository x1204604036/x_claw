import asyncio
import sqlite3
from contextlib import closing
import tempfile
from pathlib import Path

from x_claw.memory.store import SessionStore


async def check_memory() -> None:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "sessions.db"
        store = SessionStore(path)
        await store.initialize()
        session = await store.create_session()
        sid = session["session_id"]
        request = await store.begin_request(sid, "message-1")
        assert request["status"] == "new"
        await store.mark_side_effect(request["id"])
        result = await store.complete(sid, request["id"], "message-1", "hello", "ollama", {"content": "world", "steps": 1, "tool_calls": []})
        assert result["turn_id"]
        reopened = SessionStore(path)
        await reopened.initialize()
        assert (await reopened.turns(sid))[0]["assistant_text"] == "world"
        assert (await reopened.begin_request(sid, "message-1"))["status"] == "succeeded"
        assert (await reopened.begin_request(sid, "message-1"))["side_effect_started"] == 1
        another = await reopened.create_session()
        assert await reopened.turns(another["session_id"]) == []
        active = await reopened.create_session()
        running = await reopened.begin_request(active["session_id"], "active-message")
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE sessions SET last_active_at=0 WHERE id=?", (sid,))
            db.execute("UPDATE sessions SET last_active_at=0 WHERE id=?", (active["session_id"],))
        assert await reopened.cleanup(7) == 1
        assert await reopened.get_session(sid) is None
        assert await reopened.get_session(active["session_id"]) is not None
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE chat_requests SET created_at=0 WHERE id=?", (running["id"],))
        assert await reopened.cleanup(7) == 1
        assert await reopened.delete_session(another["session_id"])
        assert not await reopened.delete_session(another["session_id"])
    print("memory: ok")


if __name__ == "__main__":
    asyncio.run(check_memory())
