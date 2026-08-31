"""Deterministic classification of what the user wants."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Intent:
    """What the user wants, independent from the selected executor or Agent."""

    name: str
    confidence: float
    reason: str


class IntentService:
    """Classify a query without deciding which Agent should execute it."""

    _review_words = ("审查", "风险", "安全", "测试", "review")
    _research_words = ("代码", "项目", "架构", "分析", "research")

    def detect(self, query: str) -> Intent:
        normalized = query.lower()
        if any(word in normalized for word in self._review_words):
            return Intent("review", 0.9, "Query 包含审查或风险关键词")
        if any(word in normalized for word in self._research_words):
            return Intent("code_research", 0.85, "Query 包含代码分析关键词")
        return Intent("general", 0.5, "未命中专用意图规则")
