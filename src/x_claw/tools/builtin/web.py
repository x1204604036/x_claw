"""Agent-facing Tavily web search and page extraction tools."""

from __future__ import annotations

from typing import Any

from ...config import WebConfig
from ...web.providers import TavilyClient
from ...web.security import validate_public_http_url
from ..context import ToolContext


class WebSearchTool:
    name = "web_search"
    description = (
        "使用 Tavily 搜索互联网，适用于实时信息、事实核验和查找可靠来源；"
        "返回标题、URL、摘要和相关性分数。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 500},
            "search_depth": {
                "type": "string",
                "enum": ["basic", "advanced"],
            },
            "max_results": {"type": "integer", "minimum": 1, "maximum": 20},
            "topic": {
                "type": "string",
                "enum": ["general", "news", "finance"],
            },
            "time_range": {
                "type": "string",
                "enum": ["day", "week", "month", "year"],
            },
            "include_domains": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 20,
            },
            "exclude_domains": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 20,
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    }

    def __init__(self, client: TavilyClient, config: WebConfig) -> None:
        self.client = client
        self.config = config

    async def execute(
        self,
        arguments: dict[str, Any],
        context: ToolContext | None,
    ) -> dict[str, Any]:
        include_domains = _domains(arguments.get("include_domains", []))
        exclude_domains = _domains(arguments.get("exclude_domains", []))
        max_results = min(
            int(arguments.get("max_results", self.config.max_results)),
            self.config.max_results,
        )
        search_depth = str(arguments.get("search_depth", self.config.search_depth))
        response = await self.client.search(
            str(arguments["query"]),
            search_depth=search_depth,
            max_results=max_results,
            topic=str(arguments.get("topic", "general")),
            time_range=arguments.get("time_range"),
            include_domains=include_domains,
            exclude_domains=exclude_domains,
        )
        return {
            "provider": "tavily",
            "query": response.query,
            "search_depth": search_depth,
            "result_count": len(response.results),
            "results": [
                {
                    "title": item.title,
                    "url": item.url,
                    "snippet": item.content[:4000],
                    "score": item.score,
                    "published_date": item.published_date,
                }
                for item in response.results
            ],
            "response_time": response.response_time,
            "request_id": response.request_id,
        }


class WebFetchTool:
    name = "web_fetch"
    description = (
        "使用 Tavily Extract 读取指定公网网页并返回 Markdown 正文；"
        "适合在 web_search 后核对关键来源。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "minLength": 1, "maxLength": 4096},
            "query": {"type": "string", "minLength": 1, "maxLength": 500},
            "extract_depth": {
                "type": "string",
                "enum": ["basic", "advanced"],
            },
        },
        "required": ["url"],
        "additionalProperties": False,
    }

    def __init__(self, client: TavilyClient, config: WebConfig) -> None:
        self.client = client
        self.config = config

    async def execute(
        self,
        arguments: dict[str, Any],
        context: ToolContext | None,
    ) -> dict[str, Any]:
        url = validate_public_http_url(str(arguments["url"]))
        response = await self.client.extract(
            url,
            query=arguments.get("query"),
            extract_depth=str(arguments.get("extract_depth", "basic")),
        )
        selected = response.results[0] if response.results else None
        content = selected.raw_content if selected else ""
        content_chars = len(content)
        return {
            "provider": "tavily",
            "url": selected.url if selected else url,
            "content": content[: self.config.fetch_max_chars],
            "content_chars": content_chars,
            "truncated": content_chars > self.config.fetch_max_chars,
            "failed_results": [
                {"url": item.url, "error": item.error}
                for item in response.failed_results
            ],
            "response_time": response.response_time,
            "request_id": response.request_id,
        }


def _domains(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > 20:
        raise ValueError("域名过滤必须是不超过 20 项的字符串数组")
    domains = tuple(str(item).strip().lower() for item in value)
    if any(not item or "://" in item or "/" in item for item in domains):
        raise ValueError("域名过滤项必须是纯域名")
    return domains
