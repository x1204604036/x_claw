"""Hybrid recall, stale vector protection, backfill and lexical fallback."""
import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace

import httpx

from x_claw.config.settings import EmbeddingConfig
from x_claw.memory.embedding import EmbeddingClient
from x_claw.memory.long_term import LongTermMemoryStore
from x_claw.memory.semantic import SemanticMemory


async def check_semantic() -> None:
    config = EmbeddingConfig("embedding-test", "http://embedding.test/v1")
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/embeddings"
        text = __import__("json").loads(request.content)["input"]
        vector = [1.0, 0.0] if "颜色" in text or "色彩" in text else [0.0, 1.0]
        return httpx.Response(200, json={"data": [{"embedding": vector}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        embedder = EmbeddingClient(config, client)
        assert await embedder.embed("色彩") == [1.0, 0.0]

    with tempfile.TemporaryDirectory() as directory:
        store = LongTermMemoryStore(Path(directory) / "memory.db")
        await store.initialize()
        color = await store.upsert("local", "preference", "喜欢的颜色", "我喜欢蓝色")
        doctor = await store.upsert("local", "fact", "职业", "我是医生")
        class FakeEmbedder:
            config = SimpleNamespace(base_url="http://embedding.test/v1", model="embedding-test")
            fail = False
            async def embed(self, text):
                if self.fail:
                    raise TimeoutError("embedding unavailable")
                if "颜色" in text or "色彩" in text:
                    return [1.0, 0.0]
                if "职业" in text or "医生" in text:
                    return [0.0, 1.0]
                return [-1.0, 0.0]
        fake = FakeEmbedder()
        semantic = SemanticMemory(store, fake)
        assert await semantic.search("local", "最中意的色彩是什么") == []
        while await semantic.index_once():
            pass
        other_embedder = FakeEmbedder()
        other_embedder.config = SimpleNamespace(base_url="https://embedding.test/v1", model="embedding-test")
        other_semantic = SemanticMemory(store, other_embedder)
        while await other_semantic.index_once():
            pass
        assert len(await store.indexed_vectors("local", semantic.model_id)) == 2
        assert len(await store.indexed_vectors("local", other_semantic.model_id)) == 2
        assert not await store.save_embedding(color["id"], color["version"] - 1, semantic.model_id, [0.0, 1.0])
        assert (await semantic.search("local", "最中意的色彩是什么"))[0]["id"] == color["id"]
        assert await semantic.search("other", "最中意的色彩是什么") == []
        assert await semantic.search("local", "天气预报") == []
        assert (await semantic.search("local", "我的职业是什么"))[0]["id"] == doctor["id"]

        await store.update("local", color["id"], "我喜欢绿色")
        assert not any(item["id"] == color["id"] for item in await semantic.search("local", "最中意的色彩是什么"))
        assert await semantic.index_once()
        assert (await semantic.search("local", "最中意的色彩是什么"))[0]["content"] == "我喜欢绿色"
        assert not any(item["id"] == color["id"] for item in await other_semantic.search("local", "最中意的色彩是什么"))
        assert await other_semantic.index_once()
        fake.fail = True
        assert (await semantic.search("local", "我的职业是什么"))[0]["id"] == doctor["id"]
        fake.fail = False
        assert await store.delete("local", color["id"])
        assert not any(item["id"] == color["id"] for item in await semantic.search("local", "最中意的色彩是什么"))
        def old_schema(db):
            db.execute("DROP TABLE memory_embeddings")
            db.execute("""CREATE TABLE memory_embeddings (
                memory_id TEXT PRIMARY KEY REFERENCES long_term_memories(id) ON DELETE CASCADE,
                memory_version INTEGER NOT NULL,model_id TEXT NOT NULL,
                dimension INTEGER NOT NULL,vector BLOB NOT NULL)""")
        await store._call(old_schema)
        await store._call(lambda db: db.execute(
            "INSERT INTO memory_embeddings VALUES (?,?,?,?,?)",
            (doctor["id"], doctor["version"], semantic.model_id, 2, __import__("struct").pack("<2f", 0.0, 1.0))))
        await store.initialize()
        assert len(await store.indexed_vectors("local", semantic.model_id)) == 1
        assert await store.save_embedding(doctor["id"], doctor["version"], other_semantic.model_id, [0.0, 1.0])
        assert len(await store.indexed_vectors("local", other_semantic.model_id)) == 1
    print("semantic memory: ok")


if __name__ == "__main__":
    asyncio.run(check_semantic())
