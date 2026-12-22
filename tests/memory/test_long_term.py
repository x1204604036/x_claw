"""Behavior checks for memory that survives a conversation boundary."""
import asyncio
import tempfile
from pathlib import Path

from x_claw.memory.long_term import LongTermMemoryStore


async def check_long_term() -> None:
    with tempfile.TemporaryDirectory() as directory:
        store = LongTermMemoryStore(Path(directory) / "memories.sqlite3")
        await store.initialize()
        first = await store.upsert("local", "preference", "喜欢的颜色", "我喜欢红色", "turn-1")
        assert first["content"] == "我喜欢红色"
        assert len(await store.search("local", "我喜欢什么颜色")) == 1
        assert await store.search("other", "我喜欢什么颜色") == []
        assert await store.search("local", "天气预报") == []
        again = await store.upsert("local", "preference", "喜欢的颜色", "我喜欢蓝色", "turn-2")
        assert again["id"] == first["id"]
        assert "红色" not in (await store.search("local", "我喜欢什么颜色"))[0]["content"]
        assert (await store.upsert("local", "preference", "喜欢的颜色", "我喜欢蓝色", "turn-2"))["id"] == first["id"]
        assert await store.delete("local", first["id"])
        assert await store.search("local", "我喜欢什么颜色") == []
    print("long-term memory: ok")


if __name__ == "__main__":
    asyncio.run(check_long_term())
