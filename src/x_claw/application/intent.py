"""Small deterministic Query classifier used before selecting an Agent."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Intent:
    name: str
    recommended_agent: str
    reason: str


class IntentService:
    _review_words = ("审查", "风险", "安全", "测试", "review")
    _research_words = ("代码", "项目", "架构", "分析", "research")

    def detect(self, query: str, *, default_agent: str) -> Intent:
        normalized = query.lower()
        if any(word in normalized for word in self._review_words):
            return Intent("review", "reviewer", "Query 包含审查或风险关键词")
        if any(word in normalized for word in self._research_words):
            return Intent("code_research", "researcher", "Query 包含代码分析关键词")
        return Intent("general", default_agent, "使用默认通用 Agent")
