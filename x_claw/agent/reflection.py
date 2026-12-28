"""Deterministic reflection guard for repeated or unhelpful searches.

This adds zero model calls. After each ReAct tool step, ``ReflectionGate.step``
inspects the ``web_search`` calls in that step. When the same query is repeated
or consecutive searches fail to return on-topic, non-empty results, it returns a
short ``[检索反思]`` hint that is appended to the conversation so the *same*
loop can change strategy instead of spinning until ``max_steps``.

All state lives in a plain JSON-serializable dict owned by the caller, so both
the in-memory ReAct loop and the durable checkpoint runtime can persist it.
"""
from __future__ import annotations

import json
import re
from typing import Any

from x_claw.config.settings import ReflectionConfig
from x_claw.context.builder import terms

# Words that describe *when* or *what kind* of information, not *which entity*.
# Stripping them lets "北京明天天气预报", "明天北京天气 forecast" and
# "北京天气 forecast tomorrow" share one signature: {"北京"}.
_GENERIC = re.compile(
    r"(明天|今天|后天|昨天|天气|预报|气温|温度|查询|一下|请问|帮我|怎么样|多少|"
    r"forecast|weather|tomorrow|today|the|for|of|to|in|on|a|an|"
    r"\s|[^\w\u4e00-\u9fff])",
    re.IGNORECASE,
)

# Common city aliases so an English-language source about Beijing still counts
# as on-topic for a Chinese query mentioning 北京.
_ALIASES: dict[str, tuple[str, ...]] = {
    "北京": ("beijing",),
    "上海": ("shanghai",),
    "广州": ("guangzhou",),
    "深圳": ("shenzhen",),
    "杭州": ("hangzhou",),
    "成都": ("chengdu",),
    "南京": ("nanjing",),
    "武汉": ("wuhan",),
    "西安": ("xian", "xi'an"),
    "中国": ("china",),
}

_MAX_QUERIES = 16


def _signature(query: str) -> frozenset[str]:
    """Entity signature of a query, stripped of generic time/type words."""
    cleaned = _GENERIC.sub("", query or "")
    tokens = terms(cleaned)
    return frozenset(tokens) if tokens else frozenset(terms(query or ""))


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _blob(result: dict[str, Any]) -> str:
    entries = result.get("results")
    if not isinstance(entries, list):
        return ""
    return " ".join(
        f"{item.get('title', '')} {item.get('content', '')} {item.get('url', '')}"
        for item in entries if isinstance(item, dict)
    ).lower()


def _has_body(result: dict[str, Any]) -> bool:
    entries = result.get("results")
    if not isinstance(entries, list):
        return False
    return any(
        isinstance(item, dict) and str(item.get("content") or "").strip()
        for item in entries
    )


def _on_topic(signature: frozenset[str], result: dict[str, Any]) -> bool:
    if not signature:
        return True  # no extractable entity; cannot judge relevance
    blob = _blob(result)
    for token in signature:
        if token in blob:
            return True
        for alias in _ALIASES.get(token, ()):
            if alias in blob:
                return True
    return False


class ReflectionGate:
    """Zero-cost guard that nudges the loop to reconsider failed searches."""

    def __init__(self, config: ReflectionConfig | None = None):
        self.config = config or ReflectionConfig()

    @staticmethod
    def blank_state() -> dict[str, Any]:
        return {"signatures": [], "queries": [], "stale_rounds": 0, "hints": 0}

    def step(self, state: dict[str, Any], tool_events: list[dict[str, Any]]) -> str | None:
        """Inspect one step's tool events, update ``state``, return an optional hint.

        Each event is ``{"name": str, "arguments": dict, "result": str}``. Only
        ``web_search`` events are considered; all other tools are ignored.
        """
        if not self.config.enabled:
            return None
        state.setdefault("signatures", [])
        state.setdefault("queries", [])
        state.setdefault("stale_rounds", 0)
        state.setdefault("hints", 0)

        searches = [event for event in tool_events if event.get("name") == "web_search"]
        if not searches:
            return None

        repeated: list[str] = []
        unhelpful: list[str] = []
        seen: list[list[str]] = state["signatures"]
        for event in searches:
            arguments = event.get("arguments") if isinstance(event.get("arguments"), dict) else {}
            query = str(arguments.get("query") or "").strip()
            signature = _signature(query)
            signature_list = sorted(signature)
            try:
                parsed = json.loads(event.get("result")) if isinstance(event.get("result"), str) else None
            except (ValueError, TypeError):
                parsed = None
            duplicate = any(
                _jaccard(signature, frozenset(prev)) >= self.config.similarity_threshold
                for prev in seen
            )
            if duplicate:
                repeated.append(query or "(空查询)")
            elif (not isinstance(parsed, dict) or "error" in parsed
                  or not _has_body(parsed) or not _on_topic(signature, parsed)):
                unhelpful.append(query or "(空查询)")
            if query:
                state["queries"].append(query)
            if signature_list and signature_list not in seen:
                seen.append(signature_list)
        state["signatures"] = seen[-_MAX_QUERIES:]
        state["queries"] = state["queries"][-_MAX_QUERIES:]

        problems = repeated + unhelpful
        if problems:
            state["stale_rounds"] = int(state["stale_rounds"]) + 1
        else:
            state["stale_rounds"] = 0

        # Immediate nudge on an exact/near-duplicate query, otherwise wait for a
        # short streak of stale rounds so a single imperfect result is tolerated.
        trigger = bool(repeated) or int(state["stale_rounds"]) >= self.config.max_stale_rounds
        if not trigger:
            return None

        state["hints"] = int(state["hints"]) + 1
        tried = list(dict.fromkeys(state["queries"][-6:]))
        tried_text = "、".join(f"「{item}」" for item in tried) or "（无）"
        if int(state["hints"]) >= self.config.max_hints:
            return (
                "[检索反思] 已连续多次检索仍未拿到与问题匹配、非空的可信资料"
                f"（已尝试：{tried_text}）。请停止继续重复调用 web_search / read_webpage，"
                "基于已获得的资料如实作答并说明信息缺失或受限；若确实无法确认，"
                "明确告知用户无法获取，不要编造数据、地点、日期或来源链接。"
            )
        reason = "重复了相近的搜索词" if repeated else "搜索结果与目标实体/主题不符或为空"
        return (
            f"[检索反思] 上一轮检索未有效回答问题：{reason}"
            f"（已尝试：{tried_text}）。不要仅改动词序重复同样的查询，请改变策略："
            "先用 current_time 确认当前日期并把「明天/今天」换算成绝对日期；"
            "换用包含具体地点与日期的中英文关键词；调整 topic 或取消 time_range；"
            "若找到可信来源可用 read_webpage 读取全文。"
            "如果换策略后仍无匹配资料，请如实说明限制并停止搜索，不要虚构结果。"
        )
