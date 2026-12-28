"""Tavily search and public webpage extraction via its asynchronous HTTP API."""
import json
from urllib.parse import urlsplit

import httpx

from x_claw.config.settings import SearchConfig
from x_claw.tools.registry import ToolDefinition, ToolRegistry


class TavilyTools:
    def __init__(self, config: SearchConfig, max_result_bytes: int = 16000,
                 client: httpx.AsyncClient | None = None):
        self.config = config
        self.max_result_bytes = max_result_bytes
        self.client = client or httpx.AsyncClient(timeout=config.timeout_seconds, follow_redirects=False)
        self._owns_client = client is None

    async def aclose(self):
        if self._owns_client:
            await self.client.aclose()

    async def _request(self, endpoint, payload):
        try:
            response = await self.client.post(
                f"https://api.tavily.com/{endpoint}", json=payload,
                headers={"Authorization": f"Bearer {self.config.api_key}"},
                timeout=self.config.timeout_seconds,
            )
        except httpx.TimeoutException:
            raise ValueError("Tavily request timeout; try again later") from None
        except httpx.RequestError:
            raise ValueError("Tavily connection failed") from None
        if response.status_code != 200:
            # Never return provider response bodies or request headers (may contain secrets).
            raise ValueError(f"Tavily request failed (HTTP {response.status_code})")
        try:
            data = response.json()
        except ValueError:
            raise ValueError("Tavily returned invalid JSON") from None
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise ValueError("Tavily returned an invalid result structure")
        return data

    def _fit(self, result):
        """Bound serialized UTF-8 bytes while preserving valid JSON and source URLs.

        Shrink the longest body fairly across results down to a readable floor
        before dropping whole results; never reduce one source to empty content
        while other sources still hold long bodies.
        """
        result["truncated"] = False
        encode = lambda data: json.dumps(data, ensure_ascii=False).encode("utf-8")
        floor = 80
        rows = result.get("results") if isinstance(result.get("results"), list) else [result]
        while len(encode(result)) > self.max_result_bytes:
            result["truncated"] = True
            bodies = [row for row in rows if isinstance(row, dict) and isinstance(row.get("content"), str) and len(row["content"]) > floor]
            if bodies:
                row = max(bodies, key=lambda item: len(item["content"]))
                row["content"] = row["content"][:max(floor, len(row["content"]) // 2)]
                continue
            titles = [row for row in rows if isinstance(row, dict) and isinstance(row.get("title"), str) and len(row["title"]) > floor]
            if titles:
                row = max(titles, key=lambda item: len(item["title"]))
                row["title"] = row["title"][:max(floor, len(row["title"]) // 2)]
                continue
            if "results" in result and len(result["results"]) > 1:
                result["results"].pop()
                continue
            single = rows[0] if rows else None
            if isinstance(single, dict) and isinstance(single.get("content"), str) and single["content"]:
                single["content"] = single["content"][:len(single["content"]) // 2]
                continue
            raise ValueError("Web result metadata exceeds tool result budget")
        return result

    async def web_search(self, query: str, topic: str = "general", time_range: str | None = None):
        query = query.strip()
        if not query:
            raise ValueError("query must not be blank")
        payload = {"query": query, "topic": topic, "max_results": self.config.max_results,
                   "search_depth": self.config.search_depth, "include_answer": False,
                   "include_raw_content": False}
        if time_range is not None:
            payload["time_range"] = time_range
        data = await self._request("search", payload)
        results = []
        for item in data["results"][:self.config.max_results]:
            if not isinstance(item, dict) or not isinstance(item.get("url"), str):
                raise ValueError("Tavily returned an invalid search result")
            results.append({"url": item["url"], "title": str(item.get("title") or ""),
                            "content": str(item.get("content") or ""),
                            "published_date": item.get("published_date")})
        return self._fit({"query": query, "results": results})

    async def read_webpage(self, url: str):
        try:
            parsed = urlsplit(url)
            valid = parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("url must be an HTTP(S) URL without credentials")
        data = await self._request("extract", {"urls": [url], "format": "markdown", "extract_depth": "basic"})
        # Extract can fail per URL even with HTTP 200; do not expose provider errors.
        if not data["results"]:
            raise ValueError("Tavily could not extract this webpage")
        item = data["results"][0]
        if not isinstance(item, dict) or not isinstance(item.get("raw_content"), str) or not item["raw_content"].strip():
            raise ValueError("Tavily returned no readable webpage content")
        return self._fit({"url": url, "content": item["raw_content"], "format": "markdown"})


def register_search_tools(registry: ToolRegistry, service: TavilyTools):
    registry.register(ToolDefinition("web_search", "搜索互联网获取最新信息和来源链接；需要全文时使用 read_webpage。", {
        "type": "object", "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 1000},
            "topic": {"type": "string", "enum": ["general", "news"]},
            "time_range": {"type": "string", "enum": ["day", "week", "month", "year"]},
        }, "required": ["query"],
    }, service.web_search, read_only=True))
    registry.register(ToolDefinition("read_webpage", "读取已知公开网页 URL 的正文，返回 Markdown；不支持登录或网页交互。", {
        "type": "object", "properties": {"url": {"type": "string", "minLength": 1, "maxLength": 2048}},
        "required": ["url"],
    }, service.read_webpage, read_only=True))
