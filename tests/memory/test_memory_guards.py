"""Regression checks for guarded writes and lexical/global recall."""
import asyncio
import tempfile
import sqlite3
from contextlib import closing
from pathlib import Path

from x_claw.memory.long_term import LongTermMemoryStore


async def check_memory_guards():
    with tempfile.TemporaryDirectory() as directory:
        store = LongTermMemoryStore(Path(directory) / "memory.db")
        await store.initialize()
        def candidate(content, **extra):
            return {"category": "preference", "key": "颜色", "content": content,
                    "evidence": content, "scope": "personal", **extra}
        assert (await store.apply_candidates("local", [candidate("喜欢蓝色")], "t2", 20))["created"] == 1
        row = (await store.list("local"))[0]
        old = candidate("喜欢红色", target_memory_id=row["id"], expected_version=row["version"])
        assert (await store.apply_candidates("local", [old], "t1", 10))["stale"] == 1
        same = candidate("喜欢蓝色", target_memory_id=row["id"], expected_version=row["version"])
        assert (await store.apply_candidates("local", [same], "t3", 30))["unchanged"] == 1
        assert (await store.list("local"))[0]["updated_at"] == row["updated_at"]
        await store.update("local", row["id"], "喜欢绿色")
        assert (await store.apply_candidates("local", [old], "t4", 40))["protected"] == 1
        await store.delete("local", row["id"])
        tombstone = (await store.list("local", include_deleted=True))[0]
        assert tombstone["content"] == "" and tombstone["evidence"] == ""
        assert (await store.apply_candidates("local", [candidate("喜欢红色")], "t5", 50))["protected"] == 1
        assert await store.list("local") == []
        pinned = await store.upsert("local", "preference", "回答长度", "回答尽量简洁", scope="global")
        recalled = await store.search("local", "解释数据库事务")
        assert [item["id"] for item in recalled] == [pinned["id"]]
        await store.upsert("local", "fact", "饮品", "我喜欢咖啡")
        assert not any(item["memory_key"] == "饮品" for item in await store.search("local", "我喜欢什么颜色"))
        # Migration is additive and safe to repeat on an existing eight-column database.
        legacy = Path(directory) / "legacy.db"
        with closing(sqlite3.connect(legacy)) as db, db:
            db.execute("CREATE TABLE long_term_memories (id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,category TEXT NOT NULL,memory_key TEXT NOT NULL,content TEXT NOT NULL,source_turn_id TEXT,created_at REAL NOT NULL,updated_at REAL NOT NULL,UNIQUE(owner_id,category,memory_key))")
            db.execute("INSERT INTO long_term_memories VALUES ('old','local','fact','名字','我的名字是小明',NULL,10,20)")
        migrated = LongTermMemoryStore(legacy)
        await migrated.initialize()
        await migrated.initialize()
        row = (await migrated.list("local"))[0]
        assert row["id"] == "old" and row["source_at"] == 20 and row["version"] == 1
    print("memory guards: ok")


if __name__ == "__main__":
    asyncio.run(check_memory_guards())
