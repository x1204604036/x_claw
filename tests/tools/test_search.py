"""Offline Tavily contract, validation, errors and agent integration checks."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import tempfile

import httpx

from tests.config.loader import load_test_settings
from x_claw.agent.react import Agent
from x_claw.config.settings import Settings, SearchConfig
from x_claw.tools.registry import ToolRegistry
from x_claw.tools.search import TavilyTools, register_search_tools


async def check_search():
    defaults = Settings.load(environ={'DEFAULT_MODEL':'ollama', 'SEARCH_ENABLED':'false'})
    assert not defaults.search.enabled
    configured = Settings.load(environ={"DEFAULT_MODEL":"ollama", "SEARCH_ENABLED": "true", "TAVILY_API_KEY": "secret"})
    assert configured.search.enabled and configured.search.api_key == "secret"
    for env in ({"SEARCH_ENABLED": "yes"}, {"SEARCH_ENABLED": "true"},
                {"SEARCH_TIMEOUT_SECONDS": "0"}, {"SEARCH_TIMEOUT_SECONDS": "nan"},
                {"SEARCH_MAX_RESULTS": "21"}, {"SEARCH_DEPTH": "invalid"}):
        try:
            Settings.load(environ={'DEFAULT_MODEL':'ollama', 'SEARCH_ENABLED':'false', **env})
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid search configuration accepted: {env}")

    requests = []
    def respond(request):
        requests.append(request)
        assert request.headers["Authorization"] == "Bearer secret"
        body = json.loads(request.content)
        if request.url.path == "/search":
            assert body["query"] == "latest Python"
            assert body["max_results"] == 3 and body["search_depth"] == "basic"
            assert body["include_answer"] is False and body["include_raw_content"] is False
            assert body["time_range"] == "week" and body["topic"] == "news"
            return httpx.Response(200, json={"results": [{"title": "Python news", "url": "https://example.com/a",
                "content": "中" * 10000, "score": 0.9, "published_date": "2026-12-24"}]})
        assert request.url.path == "/extract"
        assert body["urls"] == ["https://example.com/a"] and body["format"] == "markdown"
        return httpx.Response(200, json={"results": [{"url": "https://example.com/a", "raw_content": "# Article\n" + "中" * 10000}], "failed_results": []})

    config = SearchConfig(enabled=True, api_key="secret", max_results=3)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        service = TavilyTools(config, max_result_bytes=2000, client=client)
        tools = ToolRegistry()
        register_search_tools(tools, service)
        for name, arguments in [("web_search", {"query": " "}), ("web_search", {"query": "x", "topic": "bad"}),
                                ("read_webpage", {"url": "file:///etc/passwd"}),
                                ("read_webpage", {"url": "https://user:pass@example.com"})]:
            assert "error" in json.loads(await tools.execute(name, arguments))
        assert not requests
        result = json.loads(await tools.execute("web_search", {"query": "latest Python", "topic": "news", "time_range": "week"}))
        assert result["results"][0]["url"] == "https://example.com/a"
        assert result["results"][0]["published_date"] == "2026-12-24"
        assert result["truncated"] and len(json.dumps(result, ensure_ascii=False).encode()) <= 2000
        result = json.loads(await tools.execute("read_webpage", {"url": "https://example.com/a"}))
        assert result["content"].startswith("# Article") and result["truncated"]
        assert len(json.dumps(result, ensure_ascii=False).encode()) <= 2000

        class Models:
            async def chat(self, model, messages, schemas):
                assert {s["function"]["name"] for s in schemas} == {"web_search", "read_webpage"}
                if messages[-1]["role"] == "user":
                    return {"tool_calls": [{"id": "read", "function": {"name": "read_webpage", "arguments": '{"url":"https://example.com/a"}'}}]}
                assert json.loads(messages[-1]["content"])["url"] == "https://example.com/a"
                return {"content": "Article summary"}
        assert (await Agent(Models(), tools, 2, 5).run("test", [{"role": "user", "content": "summarize"}]))["content"] == "Article summary"
        await service.aclose()
        assert not client.is_closed  # injected clients remain caller-owned

    fixtures = [httpx.Response(401, text="secret"), httpx.Response(429, text="secret"),
                httpx.Response(503, text="secret"), httpx.Response(200, text="not json"),
                httpx.Response(200, json={}), httpx.Response(200, json={"results": [], "failed_results": [{"url": "https://example.com/a", "error": "secret"}]})]
    for response in fixtures:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: response)) as client:
            tools = ToolRegistry()
            register_search_tools(tools, TavilyTools(config, client=client))
            result = json.loads(await tools.execute("read_webpage", {"url": "https://example.com/a"}))
            assert "error" in result and "secret" not in result["error"]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"results": []}))) as client:
        tools = ToolRegistry()
        register_search_tools(tools, TavilyTools(config, client=client))
        result = json.loads(await tools.execute("web_search", {"query": "nothing"}))
        assert result["results"] == [] and not result["truncated"]
    def timeout(request):
        raise httpx.ReadTimeout("secret", request=request)
    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
        tools = ToolRegistry()
        register_search_tools(tools, TavilyTools(config, client=client))
        assert "timeout" in json.loads(await tools.execute("read_webpage", {"url": "https://example.com/a"}))["error"].lower()
    def cancel(request):
        raise asyncio.CancelledError()
    async with httpx.AsyncClient(transport=httpx.MockTransport(cancel)) as client:
        tools = ToolRegistry()
        register_search_tools(tools, TavilyTools(config, client=client))
        try:
            await tools.execute("read_webpage", {"url": "https://example.com/a"})
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("request cancellation swallowed")
    owned = TavilyTools(config)
    await owned.aclose()
    assert owned.client.is_closed

    # Application assembly exposes both tools only when enabled, and closes its owned client.
    from x_claw.web.app import create_app
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), search=config, tool_root=root / "tools",
                           database=root / "sessions.db", log_file=root / "app.log",
                           model_io_log_file=root / "model.log", request_flow_log_file=root / "flow.log")
        app = create_app(settings)
        handler = app.state.agent.tools._tools["web_search"].handler
        async with app.router.lifespan_context(app):
            assert "read_webpage" in app.state.agent.tools.catalog
        assert handler.__self__.client.is_closed
        disabled = create_app(replace(settings, search=SearchConfig()))
        async with disabled.router.lifespan_context(disabled):
            assert "web_search" not in disabled.state.agent.tools.catalog
            assert "read_webpage" not in disabled.state.agent.tools.catalog
    print("search: ok")


if __name__ == "__main__":
    asyncio.run(check_search())
