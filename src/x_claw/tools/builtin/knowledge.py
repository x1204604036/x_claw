from __future__ import annotations

from typing import Any

from ...retrieval import KnowledgeRetriever
from ..context import ToolContext


class KnowledgeSearchTool:
    name = "knowledge_search"
    description = (
        "检索本地知识库中已索引的项目文档，返回可引用的片段和来源。"
        "适用于项目规范、内部手册和非实时知识。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 1000},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20},
        },
        "required": ["query"],
        "additionalProperties": False,
    }

    def __init__(self, retriever: KnowledgeRetriever) -> None:
        self.retriever = retriever

    async def execute(
        self,
        arguments: dict[str, Any],
        context: ToolContext | None,
    ) -> dict[str, Any]:
        result = self.retriever.search(
            str(arguments["query"]),
            limit=int(arguments["limit"]) if "limit" in arguments else None,
        )
        return {
            "query": result.query,
            "result_count": len(result.citations),
            "context": result.context,
            "citations": [
                {
                    "citation_id": item.citation_id,
                    "document_id": item.document_id,
                    "chunk_id": item.chunk_id,
                    "title": item.title,
                    "source_uri": item.source_uri,
                    "snippet": item.snippet,
                    "score": item.score,
                    "keyword_score": item.keyword_score,
                    "vector_score": item.vector_score,
                }
                for item in result.citations
            ],
        }
