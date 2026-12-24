"""Budget-independent hybrid skill lookup, with lexical fallback."""
import asyncio
import logging

from x_claw.context.builder import terms
from x_claw.memory.semantic import cosine
from x_claw.skills.validator import validate_definition


logger = logging.getLogger(__name__)


class SkillRetriever:
    def __init__(self, store, tools, embedder=None, *, min_similarity=0.65, query_timeout_seconds=3):
        self.store, self.tools, self.embedder = store, tools, embedder
        self.min_similarity, self.query_timeout_seconds = min_similarity, query_timeout_seconds
        self.model_id = f"{embedder.config.base_url.rstrip('/')}|{embedder.config.model}" if embedder else None

    @staticmethod
    def text(item):
        definition = item["definition"]
        return definition["name"] + "\n" + definition["description"] + "\n" + "\n".join(definition["triggers"])

    async def index_once(self):
        if not self.embedder:
            return False
        vectors = await self.store.vectors(self.model_id)
        for item in await self.store.list():
            if item["status"] == "active" and item["id"] not in vectors:
                vector = await self.embedder.embed(self.text(item))
                await self.store.save_vector(item["id"], item["version"], self.model_id, vector)
                return True
        return False

    async def search(self, query, limit=2):
        if limit <= 0:
            return []
        items = []
        for item in await self.store.list():
            if item["status"] != "active":
                continue
            try:
                validate_definition(item["definition"], self.tools)
            except ValueError:
                continue
            items.append(item)
        query_terms = terms(query)
        vectors = await self.store.vectors(self.model_id) if self.embedder and items else {}
        query_vector = None
        if vectors:
            try:
                async with asyncio.timeout(self.query_timeout_seconds):
                    query_vector = await self.embedder.embed(query)
            except Exception as exc:
                logger.warning("skill embedding recall failed (%s); using lexical recall", type(exc).__name__)
        ranked = []
        for item in items:
            lexical = len(query_terms & terms(self.text(item))) / len(query_terms) if query_terms else 0
            semantic = cosine(query_vector, vectors[item["id"]]) if query_vector and item["id"] in vectors else -1
            if lexical < 0.2 and semantic < self.min_similarity:
                continue
            item["relevance"] = max(lexical, semantic)
            item["semantic_similarity"] = semantic if semantic >= 0 else None
            ranked.append(item)
        return sorted(ranked, key=lambda item: (item["relevance"], item["updated_at"]), reverse=True)[:limit]
