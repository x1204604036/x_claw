"""Built-in Tool composition.

Keeping registration in one explicit function makes the available Agent
capabilities easy to find without hiding them behind decorators or plugins.
"""

from .builtin import (
    FileInfoTool,
    ListFilesTool,
    ReadFileTool,
    SearchTextTool,
    WriteFileTool,
    WebFetchTool,
    WebSearchTool,
    KnowledgeSearchTool,
)
from .calculator import CalculatorTool
from .registry import ToolRegistry
from ..config import AppConfig
from ..web.providers import TavilyClient
from ..retrieval import KnowledgeRetriever


def build_tool_registry(
    config: AppConfig | None = None,
    *,
    tavily_client: TavilyClient | None = None,
    knowledge_retriever: KnowledgeRetriever | None = None,
) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(CalculatorTool())
    registry.register(ListFilesTool())
    registry.register(ReadFileTool())
    registry.register(FileInfoTool())
    registry.register(SearchTextTool())
    registry.register(WriteFileTool())
    if config is not None and config.retrieval.enabled and knowledge_retriever:
        registry.register(KnowledgeSearchTool(knowledge_retriever))
    if config is not None and config.web.enabled:
        client = tavily_client or TavilyClient(config.web)
        registry.register(WebSearchTool(client, config.web))
        registry.register(WebFetchTool(client, config.web))
    return registry
