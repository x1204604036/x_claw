import json
import os
import unittest
from unittest.mock import patch

import httpx

from x_claw.application.turn import execute_turn
from x_claw.config import AppConfig, WebConfig
from x_claw.core.models import Message, ModelResponse
from x_claw.providers.fake import FakeProvider
from x_claw.storage import Database, RunStore, SessionStore
from x_claw.tools.builtin.web import WebFetchTool, WebSearchTool
from x_claw.tools.factory import build_tool_registry
from x_claw.web.errors import WebAuthenticationError, UnsafeWebUrlError
from x_claw.web.models import (
    WebExtractResponse,
    WebExtractResult,
    WebSearchResponse,
    WebSearchResult,
)
from x_claw.web.providers.tavily import TavilyClient
from x_claw.web.security import validate_public_http_url


class TavilyClientTest(unittest.IsolatedAsyncioTestCase):
    async def test_search_sends_bearer_auth_and_returns_normalized_results(self) -> None:
        captured: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["authorization"] = request.headers.get("Authorization")
            captured["path"] = request.url.path
            captured["payload"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "query": "Python 3.14 release",
                    "answer": None,
                    "images": [],
                    "results": [
                        {
                            "title": "Python 3.14.0",
                            "url": "https://www.python.org/downloads/release/python-3140/",
                            "content": "Python 3.14.0 release information.",
                            "score": 0.98,
                            "raw_content": None,
                            "published_date": "2025-10-07",
                        }
                    ],
                    "response_time": 0.12,
                    "request_id": "search-request-1",
                },
            )

        config = WebConfig(search_depth="advanced", max_results=5)
        client = TavilyClient(config, transport=httpx.MockTransport(handler))
        with patch.dict(os.environ, {"TAVILY_API_KEY": "test-key"}, clear=True):
            response = await client.search("Python 3.14 release")

        self.assertEqual(captured["authorization"], "Bearer test-key")
        self.assertEqual(captured["path"], "/search")
        self.assertEqual(
            captured["payload"],
            {
                "query": "Python 3.14 release",
                "search_depth": "advanced",
                "max_results": 5,
                "topic": "general",
                "include_answer": False,
                "include_raw_content": False,
            },
        )
        self.assertEqual(response.request_id, "search-request-1")
        self.assertEqual(response.results[0].title, "Python 3.14.0")
        self.assertAlmostEqual(response.results[0].score, 0.98)

    async def test_extract_validates_url_and_returns_markdown(self) -> None:
        captured: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["path"] = request.url.path
            captured["payload"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "url": "https://example.com/article",
                            "raw_content": "# Article\n\nVerified content.",
                            "images": [],
                        }
                    ],
                    "failed_results": [],
                    "response_time": 0.08,
                    "request_id": "extract-request-1",
                },
            )

        client = TavilyClient(WebConfig(), transport=httpx.MockTransport(handler))
        with patch.dict(os.environ, {"TAVILY_API_KEY": "test-key"}, clear=True):
            response = await client.extract(
                "https://example.com/article",
                query="verified content",
            )

        self.assertEqual(captured["path"], "/extract")
        self.assertEqual(
            captured["payload"],
            {
                "urls": "https://example.com/article",
                "query": "verified content",
                "extract_depth": "basic",
                "format": "markdown",
                "include_images": False,
                "include_usage": True,
            },
        )
        self.assertEqual(response.results[0].raw_content, "# Article\n\nVerified content.")

    async def test_missing_api_key_fails_before_network_request(self) -> None:
        requests = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal requests
            requests += 1
            return httpx.Response(500)

        client = TavilyClient(WebConfig(), transport=httpx.MockTransport(handler))
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(WebAuthenticationError, "TAVILY_API_KEY"):
                await client.search("latest news")

        self.assertEqual(requests, 0)


class WebUrlSecurityTest(unittest.TestCase):
    def test_accepts_public_https_url(self) -> None:
        self.assertEqual(
            validate_public_http_url("https://example.com/docs?q=agent"),
            "https://example.com/docs?q=agent",
        )

    def test_rejects_local_private_and_credentialed_urls(self) -> None:
        blocked = (
            "http://localhost/admin",
            "http://127.0.0.1/admin",
            "http://169.254.169.254/latest/meta-data/",
            "http://192.168.1.10/private",
            "https://user:password@example.com/private",
            "file:///etc/passwd",
        )
        for url in blocked:
            with self.subTest(url=url):
                with self.assertRaises(UnsafeWebUrlError):
                    validate_public_http_url(url)


class FakeTavilyClient:
    def __init__(self) -> None:
        self.search_arguments: dict[str, object] | None = None
        self.extract_arguments: dict[str, object] | None = None

    async def search(self, query: str, **arguments) -> WebSearchResponse:
        self.search_arguments = {"query": query, **arguments}
        return WebSearchResponse(
            query=query,
            results=(
                WebSearchResult(
                    title="Official release",
                    url="https://example.com/release",
                    content="A verified release announcement.",
                    score=0.91,
                    published_date="2026-08-20",
                ),
            ),
            response_time=0.15,
            request_id="tool-search-1",
        )

    async def extract(self, url: str, **arguments) -> WebExtractResponse:
        self.extract_arguments = {"url": url, **arguments}
        return WebExtractResponse(
            results=(WebExtractResult(url=url, raw_content="x" * 120),),
            failed_results=(),
            response_time=0.09,
            request_id="tool-extract-1",
        )


class WebToolTest(unittest.IsolatedAsyncioTestCase):
    async def test_web_search_returns_citation_ready_results(self) -> None:
        client = FakeTavilyClient()
        tool = WebSearchTool(client, WebConfig())

        result = await tool.execute(
            {
                "query": "latest release",
                "topic": "news",
                "time_range": "week",
                "max_results": 3,
            },
            None,
        )

        self.assertEqual(result["provider"], "tavily")
        self.assertEqual(result["result_count"], 1)
        self.assertEqual(result["results"][0]["url"], "https://example.com/release")
        self.assertEqual(result["results"][0]["snippet"], "A verified release announcement.")
        self.assertEqual(
            client.search_arguments,
            {
                "query": "latest release",
                "search_depth": "advanced",
                "max_results": 3,
                "topic": "news",
                "time_range": "week",
                "include_domains": (),
                "exclude_domains": (),
            },
        )

    async def test_web_fetch_truncates_content_at_configured_limit(self) -> None:
        client = FakeTavilyClient()
        config = WebConfig(fetch_max_chars=1000)
        tool = WebFetchTool(client, config)
        client.extract = _long_extract

        result = await tool.execute(
            {
                "url": "https://example.com/article",
                "query": "release details",
                "extract_depth": "advanced",
            },
            None,
        )

        self.assertEqual(result["url"], "https://example.com/article")
        self.assertEqual(len(result["content"]), 1000)
        self.assertEqual(result["content_chars"], 1200)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["request_id"], "tool-extract-long")

    def test_factory_registers_web_tools_only_when_enabled(self) -> None:
        enabled = build_tool_registry(AppConfig(), tavily_client=FakeTavilyClient())
        disabled = build_tool_registry(
            AppConfig(web=WebConfig(enabled=False)),
            tavily_client=FakeTavilyClient(),
        )

        self.assertTrue({"web_search", "web_fetch"}.issubset(enabled.names()))
        self.assertFalse({"web_search", "web_fetch"} & disabled.names())

    async def test_execute_turn_exposes_web_tools_from_config(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = AppConfig(workspace=root)
            database = Database(root / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            session_id = sessions.ensure("web-tool-runtime")
            provider = FakeProvider(
                [ModelResponse(Message(role="assistant", content="ok"))]
            )

            await execute_turn(
                config,
                sessions,
                runs,
                provider,
                session_id,
                "查询最新版本",
            )

        exposed = {item["name"] for item in provider.tool_requests[0]}
        self.assertTrue({"web_search", "web_fetch"}.issubset(exposed))


async def _long_extract(url: str, **arguments) -> WebExtractResponse:
    return WebExtractResponse(
        results=(WebExtractResult(url=url, raw_content="x" * 1200),),
        failed_results=(),
        response_time=0.2,
        request_id="tool-extract-long",
    )


if __name__ == "__main__":
    unittest.main()
