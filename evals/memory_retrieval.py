"""Small live recall comparison against the configured embedding model."""
import asyncio
import json
import tempfile
from pathlib import Path

from x_claw.config.settings import Settings
from x_claw.memory.embedding import EmbeddingClient
from x_claw.memory.long_term import LongTermMemoryStore
from x_claw.memory.semantic import SemanticMemory


MEMORIES = [
    ("preference", "喜欢的颜色", "用户喜欢蓝色"),
    ("preference", "项目文档语言", "XClaw 项目文档使用中文"),
    ("fact", "职业", "用户是一名医生"),
    ("goal", "学习目标", "用户希望持续学习 Python 异步编程"),
]
CASES = [
    ("我最中意什么色彩？", "喜欢的颜色"),
    ("XClaw 的说明应该用哪种语言写？", "项目文档语言"),
    ("我的工作是什么？", "职业"),
    ("我一直想掌握哪方面的编程？", "学习目标"),
    ("明天上海天气怎么样？", None),
    ("数据库的端口是多少？", None),
]


async def main() -> None:
    settings = Settings.load()
    if settings.embedding is None:
        raise ValueError("Select an embedding model with DEFAULT_EMBEDDING before running this evaluation")
    with tempfile.TemporaryDirectory() as directory:
        store = LongTermMemoryStore(Path(directory) / "memory.db")
        await store.initialize()
        keys = {}
        for category, key, content in MEMORIES:
            keys[key] = (await store.upsert("local", category, key, content))["id"]
        embedder = EmbeddingClient(settings.embedding)
        try:
            semantic = SemanticMemory(store, embedder, min_similarity=settings.embedding.min_similarity)
            while await semantic.index_once():
                pass
            results = []
            for query, expected_key in CASES:
                lexical = [item["id"] for item in await store.search("local", query)]
                hybrid = [item["id"] for item in await semantic.search("local", query)]
                expected = keys.get(expected_key)
                results.append({"query": query, "expected": expected_key,
                                "lexical_hit": expected in lexical if expected else bool(lexical),
                                "hybrid_hit": expected in hybrid if expected else bool(hybrid),
                                "lexical_ids": lexical, "hybrid_ids": hybrid})
            positives = [item for item in results if item["expected"]]
            negatives = [item for item in results if not item["expected"]]
            print(json.dumps({
                "model": settings.embedding.model,
                "min_similarity": settings.embedding.min_similarity,
                "lexical_recall_at_4": sum(item["lexical_hit"] for item in positives) / len(positives),
                "hybrid_recall_at_4": sum(item["hybrid_hit"] for item in positives) / len(positives),
                "lexical_false_positive_rate": sum(item["lexical_hit"] for item in negatives) / len(negatives),
                "hybrid_false_positive_rate": sum(item["hybrid_hit"] for item in negatives) / len(negatives),
                "cases": results,
            }, ensure_ascii=False, indent=2))
        finally:
            await embedder.aclose()


if __name__ == "__main__":
    asyncio.run(main())
