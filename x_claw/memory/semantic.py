"""Background embedding index and hybrid lexical/semantic recall."""
import asyncio
import logging
import math
import struct

from x_claw.memory.embedding import EmbeddingClient
from x_claw.memory.long_term import LongTermMemoryStore


logger = logging.getLogger(__name__)


def cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        return -1
    denominator = math.sqrt(sum(value * value for value in left) * sum(value * value for value in right))
    return sum(a * b for a, b in zip(left, right)) / denominator if denominator else -1


class SemanticMemory:
    def __init__(self, store: LongTermMemoryStore, embedder: EmbeddingClient, *, min_similarity: float = 0.45, query_timeout_seconds: float = 3):
        self.store = store
        self.embedder = embedder
        self.model_id = f"{embedder.config.base_url.rstrip('/')}|{embedder.config.model}"
        self.min_similarity = min_similarity
        self.query_timeout_seconds = query_timeout_seconds
        self._wake = asyncio.Event()
        self._stopping = False

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stopping = True
        self._wake.set()

    async def index_once(self) -> bool:
        memory = await self.store.next_unindexed(self.model_id)
        if memory is None:
            return False
        try:
            vector = await self.embedder.embed(memory["memory_key"] + "\n" + memory["content"])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self.store.defer_embedding(memory['id'], memory['version'], self.model_id)
            logger.warning('memory embedding id=%s deferred after %s', memory['id'], type(exc).__name__)
            return True
        saved = await self.store.save_embedding(memory["id"], memory["version"], self.model_id, vector)
        logger.info("memory embedding id=%s saved=%s dimension=%s", memory["id"], saved, len(vector))
        return True

    async def run(self) -> None:
        while not self._stopping:
            self._wake.clear()
            delay = 1
            try:
                if await self.index_once():
                    continue
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("memory embedding failed; retrying")
                delay = 10
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
            except TimeoutError:
                pass

    async def search(self, owner_id: str, query: str, limit: int = 4) -> list[dict]:
        if limit <= 0:
            return []
        lexical = await self.store.search(owner_id, query, limit=max(12, limit))
        vectors = await self.store.indexed_vectors(owner_id, self.model_id)
        if not vectors:
            return lexical[:limit]
        try:
            async with asyncio.timeout(self.query_timeout_seconds):
                query_vector = await self.embedder.embed(query)
        except Exception as exc:
            logger.warning("memory query embedding failed (%s); using lexical recall", type(exc).__name__)
            return lexical[:limit]
        semantic_scores = {}
        for row in vectors:
            if row["dimension"] != len(query_vector) or len(row["vector"]) != 4 * row["dimension"]:
                continue
            vector = struct.unpack(f"<{row['dimension']}f", row["vector"])
            score = cosine(query_vector, vector)
            if score >= self.min_similarity:
                semantic_scores[row["id"]] = score
        semantic_ids = sorted(semantic_scores, key=semantic_scores.get, reverse=True)[:max(12, limit)]
        memories = {item["id"]: item for item in await self.store.list(owner_id)}
        lexical_scores = {item["id"]: item["relevance"] for item in lexical}
        fused = {}
        for rank, item in enumerate(lexical, 1):
            fused[item["id"]] = fused.get(item["id"], 0) + 1 / (60 + rank)
        for rank, memory_id in enumerate(semantic_ids, 1):
            fused[memory_id] = fused.get(memory_id, 0) + 1 / (60 + rank)
        ranked = []
        for memory_id, score in fused.items():
            memory = memories.get(memory_id)
            if memory is None:
                continue
            memory["semantic_similarity"] = semantic_scores.get(memory_id)
            memory["relevance"] = max(lexical_scores.get(memory_id, 0), semantic_scores.get(memory_id, 0))
            memory["priority"] = max(min(1, 30 * score), lexical_scores.get(memory_id, 0),
                                     0.75 if memory["scope"] == "global" else 0)
            ranked.append(memory)
        ranked.sort(key=lambda item: (item["priority"], item["updated_at"]), reverse=True)
        result, global_count = [], 0
        for memory in ranked:
            if memory["scope"] == "global":
                if global_count >= 2:
                    continue
                global_count += 1
            result.append(memory)
            if len(result) >= limit:
                break
        return result
