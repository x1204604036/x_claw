import tempfile
import unittest
import ast
from pathlib import Path


class RetrievalConfigAndSplitterTest(unittest.TestCase):
    def test_retrieval_package_does_not_depend_on_memory(self) -> None:
        source_root = Path(__file__).parents[1] / "src/x_claw/retrieval"
        violations = []
        for path in source_root.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    if "memory" in node.module or "storage.memories" in node.module:
                        violations.append((path.name, node.module))
        self.assertEqual(violations, [])

    def test_overlap_must_be_smaller_than_chunk_size(self) -> None:
        from x_claw.config import RetrievalConfig

        with self.assertRaisesRegex(ValueError, "overlap"):
            RetrievalConfig(chunk_size=100, chunk_overlap=100)

    def test_splitter_produces_bounded_overlapping_chunks(self) -> None:
        from x_claw.retrieval import TextSplitter

        chunks = TextSplitter(chunk_size=20, chunk_overlap=5).split(
            "0123456789abcdefghijklmnopqrstuvwxyz"
        )

        self.assertTrue(all(1 <= len(item) <= 20 for item in chunks))
        self.assertEqual(chunks[0][-5:], chunks[1][:5])


class KnowledgeLifecycleTest(unittest.TestCase):
    def setUp(self) -> None:
        from x_claw.config import RetrievalConfig
        from x_claw.retrieval import (
            FeatureHashEmbedder,
            KnowledgeIndexer,
            KnowledgeRepository,
            KnowledgeRetriever,
            TextSplitter,
        )
        from x_claw.storage import Database

        self.temp = tempfile.TemporaryDirectory()
        database = Database(Path(self.temp.name) / "rag.db")
        database.initialize()
        self.repository = KnowledgeRepository(database)
        self.config = RetrievalConfig(
            chunk_size=60,
            chunk_overlap=10,
            top_k=3,
            max_context_chars=180,
            embedding_dimensions=64,
        )
        embedder = FeatureHashEmbedder(64)
        self.indexer = KnowledgeIndexer(
            self.repository,
            TextSplitter(60, 10),
            embedder,
        )
        self.retriever = KnowledgeRetriever(
            self.repository,
            embedder,
            self.config,
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_rag_tables_are_independent_from_memory_tables(self) -> None:
        database = self.repository.database
        with database.connect() as connection:
            tables = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        self.assertIn("knowledge_documents", tables)
        self.assertIn("knowledge_chunks", tables)
        self.assertIn("knowledge_queries", tables)

    def test_reindexing_source_replaces_chunks_without_touching_memory(self) -> None:
        first = self.indexer.index_text(
            title="Agent 指南",
            source_uri="manual://agent-guide",
            content="Python Agent 使用工具完成任务。" * 8,
        )
        second = self.indexer.index_text(
            title="Agent 指南 v2",
            source_uri="manual://agent-guide",
            content="RAG 使用独立知识库保存项目文档。" * 6,
        )

        self.assertEqual(first.document.id, second.document.id)
        self.assertFalse(second.unchanged)
        self.assertNotEqual(first.document.content_hash, second.document.content_hash)
        self.assertTrue(
            all("Python Agent" not in item.content for item in self.repository.chunks())
        )
        with self.repository.database.connect() as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM memories").fetchone()[0],
                0,
            )

    def test_hybrid_search_returns_citations_with_bounded_context(self) -> None:
        self.indexer.index_text(
            title="部署手册",
            source_uri="manual://deploy",
            content="生产部署使用 Docker Compose。配置健康检查和滚动发布。" * 4,
        )
        self.indexer.index_text(
            title="财务说明",
            source_uri="manual://finance",
            content="季度预算和报销审批流程。" * 5,
        )

        result = self.retriever.search("Docker 部署健康检查")

        self.assertTrue(result.citations)
        self.assertEqual(result.citations[0].source_uri, "manual://deploy")
        self.assertLessEqual(len(result.context), self.config.max_context_chars)
        self.assertIn("[K1]", result.context)
        self.assertEqual(result.citations[0].citation_id, "K1")

    def test_delete_removes_document_and_chunks(self) -> None:
        indexed = self.indexer.index_text(
            title="临时文档",
            source_uri="manual://temporary",
            content="这是一段需要被删除的知识。",
        )

        self.repository.delete(indexed.document.id)

        self.assertEqual(self.repository.list_documents(), [])
        self.assertEqual(self.repository.chunks(), [])


class KnowledgeSearchToolTest(unittest.IsolatedAsyncioTestCase):
    async def test_tool_returns_citation_ready_results(self) -> None:
        from x_claw.retrieval.models import Citation, RetrievalResult
        from x_claw.tools.builtin.knowledge import KnowledgeSearchTool

        class Retriever:
            def search(self, query, *, limit=None):
                return RetrievalResult(
                    query=query,
                    context="[K1] x_claw 使用 SQLite。",
                    citations=(
                        Citation(
                            citation_id="K1",
                            document_id="doc-1",
                            chunk_id="chunk-1",
                            title="架构说明",
                            source_uri="manual://architecture",
                            snippet="x_claw 使用 SQLite。",
                            score=0.9,
                            keyword_score=1.0,
                            vector_score=0.8,
                        ),
                    ),
                )

        result = await KnowledgeSearchTool(Retriever()).execute(
            {"query": "存储架构"},
            None,
        )

        self.assertEqual(result["result_count"], 1)
        self.assertEqual(result["citations"][0]["citation_id"], "K1")
        self.assertIn("[K1]", result["context"])


if __name__ == "__main__":
    unittest.main()
