"""Offline checks for the deterministic reflection guard."""
import asyncio
import json
import tempfile
from dataclasses import replace
from pathlib import Path

from tests.config.loader import load_test_settings
from x_claw.agent.reflection import ReflectionGate, _signature
from x_claw.agent.react import Agent
from x_claw.agent.runtime import RunRuntime
from x_claw.config.settings import ReflectionConfig, SearchConfig
from x_claw.context.builder import ContextBuilder
from x_claw.memory.store import SessionStore
from x_claw.models.client import ModelRegistry
from x_claw.tools.registry import ToolDefinition, ToolRegistry
from x_claw.tools.search import TavilyTools


SAN_FRANCISCO = json.dumps({"query": "北京明天天气预报", "results": [
    {"url": "https://metaweather.com/us/san-francisco/2026/12/27",
     "title": "San Francisco - Sunday 27th December 2026 - Metaweather",
     "content": "# TomorrowSunday 27th December 2026 13.3C Partly Cloudy",
     "published_date": "Sun, 27 Dec 2026 00:00:00 GMT"}]}, ensure_ascii=False)

BEIJING = json.dumps({"query": "北京 2026-12-28 天气预报", "results": [
    {"url": "https://weather.example.com/beijing/2026-12-28",
     "title": "北京 2026年12月28日 天气预报",
     "content": "北京明天晴，气温 -3 到 5 摄氏度，北风 3 级。",
     "published_date": "Sun, 27 Dec 2026 18:00:00 GMT"}]}, ensure_ascii=False)


def _event(query, result):
    return {"name": "web_search", "arguments": {"query": query}, "result": result}


async def check_reflection():
    # Config defaults and env overrides.
    defaults = load_test_settings({})
    assert defaults.reflection.enabled
    assert defaults.reflection.max_stale_rounds == 2
    assert defaults.reflection.max_hints == 2
    overridden = load_test_settings({"REFLECTION_ENABLED": "false", "REFLECTION_MAX_HINTS": "3"})
    assert not overridden.reflection.enabled and overridden.reflection.max_hints == 3
    for env in ({"REFLECTION_MAX_STALE_ROUNDS": "0"}, {"REFLECTION_MAX_HINTS": "0"},
                {"REFLECTION_SIMILARITY_THRESHOLD": "1.5"}, {"REFLECTION_SIMILARITY_THRESHOLD": "nan"}):
        try:
            load_test_settings(env)
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid reflection config accepted: {env}")

    # Query signatures collapse generic time/type words to the target entity.
    assert _signature("北京明天天气预报") == _signature("明天北京天气 forecast")
    assert _signature("北京明天天气预报") == _signature("北京天气 forecast tomorrow")
    assert _signature("北京明天天气预报") != _signature("上海明天天气预报")

    config = ReflectionConfig(enabled=True, max_stale_rounds=2, max_hints=2)
    gate = ReflectionGate(config)
    state = ReflectionGate.blank_state()
    assert gate.step(state, [{"name": "read_file", "arguments": {"path": "a"}, "result": "{}"}]) is None
    # First on-topic, non-duplicate search: no hint.
    assert gate.step(state, [_event("北京明天天气预报", BEIJING)]) is None
    assert state["stale_rounds"] == 0
    # Reordered/near-duplicate query: immediate strategy hint, no new model call.
    hint1 = gate.step(state, [_event("明天北京天气 forecast", SAN_FRANCISCO)])
    assert hint1 and "[检索反思]" in hint1 and "current_time" in hint1
    assert state["hints"] == 1
    # Second stale round reaches the stop-and-answer hint.
    hint2 = gate.step(state, [_event("北京天气 forecast tomorrow", SAN_FRANCISCO)])
    assert hint2 and "停止" in hint2 and "[检索反思]" in hint2
    assert state["hints"] == 2
    assert json.loads(json.dumps(state)) == state  # durable-checkpoint serializable
    # Disabled gate stays silent.
    silent = ReflectionGate(ReflectionConfig(enabled=False))
    assert silent.step(ReflectionGate.blank_state(), [_event("北京明天天气预报", SAN_FRANCISCO)]) is None
    # Empty / truncated-to-empty results also count as stale.
    fresh = ReflectionGate(config)
    st = ReflectionGate.blank_state()
    assert fresh.step(st, [_event("北京明天天气预报", json.dumps({"results": [{"url": "https://x", "title": "t", "content": ""}], "truncated": True}))]) is None
    assert fresh.step(st, [_event("北京明天天气预报", json.dumps({"results": []}))]) is not None
    assert st["stale_rounds"] == 2

    # End-to-end ReAct: the model keeps issuing near-duplicate off-topic queries;
    # the reflection hint is injected and lets the loop recover without extra tools.
    saw_hint = []
    class RepeatModels:
        def __init__(self):
            self.calls = 0
        async def chat(self, model, messages, tools):
            self.calls += 1
            user_hints = [m["content"] for m in messages if m.get("role") == "user" and "[检索反思]" in str(m.get("content", ""))]
            if user_hints:
                saw_hint.append(user_hints[-1])
                return {"content": "抱歉，未能取得北京明天的可靠天气资料。"}
            queries = ["北京明天天气预报", "明天北京天气 forecast", "北京天气 forecast tomorrow"]
            query = queries[min(self.calls - 1, len(queries) - 1)]
            return {"tool_calls": [{"id": f"c{self.calls}", "type": "function",
                                    "function": {"name": "web_search", "arguments": json.dumps({"query": query})}}]}

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = replace(load_test_settings({}), max_tool_result_bytes=1024)
        tools = ToolRegistry()

        async def fake_search(query, topic="general", time_range=None):
            return json.loads(SAN_FRANCISCO)

        tools.register(ToolDefinition("web_search", "search", {
            "type": "object",
            "properties": {"query": {"type": "string"}, "topic": {"type": "string"}, "time_range": {"type": "string"}},
            "required": ["query"],
        }, fake_search, read_only=True))
        models = RepeatModels()
        traces = []
        async def trace(step, event, payload):
            traces.append((step, event, payload))
        agent = Agent(models, tools, 8, 5, reflection=config)
        result = await agent.run("ollama", [{"role": "user", "content": "明天北京天气"}],
                                 context=ContextBuilder(settings), model_config=settings.models["ollama"], trace=trace)
        assert saw_hint and "未能取得" in result["content"]
        assert any(event == "reflection" for _, event, _ in traces)
        assert result["steps"] <= 4

        # Durable path persists the reflection state and emits the same hint.
        store = SessionStore(root / "state.db")
        await store.initialize()
        sid = (await store.create_session())["session_id"]
        rid = (await store.begin_request(sid, "weather"))["id"]
        await store.start_run(sid, rid, "ollama", "明天北京天气", None)
        runtime = RunRuntime(store, rid, tools)
        dtrace = []
        async def dtrace_cb(step, event, payload):
            dtrace.append((step, event, payload))
        durable_result = await Agent(RepeatModels(), tools, 8, 5, reflection=config).run(
            "ollama", [{"role": "user", "content": "明天北京天气"}],
            context=ContextBuilder(settings), model_config=settings.models["ollama"],
            runtime=runtime, trace=dtrace_cb)
        assert "未能取得" in durable_result["content"]
        assert any(event == "reflection" for _, event, _ in dtrace)
        checkpoint = await runtime.load()
        assert checkpoint["reflection"]["hints"] >= 1
        assert json.loads(json.dumps(checkpoint["reflection"])) == checkpoint["reflection"]

    # _fit no longer leaves a single empty body while other sources stay long.
    tv = TavilyTools(SearchConfig(enabled=True, api_key="x"), max_result_bytes=900)
    fitted = tv._fit({"query": "北京天气", "results": [
        {"url": f"https://example.com/{i}", "title": "北京天气", "content": "北京晴" * 300} for i in range(4)]})
    assert len(json.dumps(fitted, ensure_ascii=False).encode("utf-8")) <= 900
    assert fitted["truncated"]
    assert all(row["content"] for row in fitted["results"])
    print("reflection: ok")


if __name__ == "__main__":
    asyncio.run(check_reflection())
