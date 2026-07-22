from __future__ import annotations

from typing import Any, Sequence


class ExtractiveSummarizer:
    """无额外模型调用的滚动摘要；后续可替换为 LLM Summarizer。"""

    method = "extractive-v1"

    def __init__(self, *, max_chars: int = 4000) -> None:
        self.max_chars = max_chars

    def summarize(
        self,
        rows: Sequence[dict[str, Any]],
        *,
        previous_summary: str | None = None,
    ) -> str:
        lines: list[str] = []
        if previous_summary:
            lines.append(previous_summary.strip())
        for row in rows:
            content = (row.get("content") or "").strip()
            if not content:
                continue
            role = row.get("role", "unknown")
            if role == "tool":
                label = f"工具 {row.get('name') or 'unknown'}"
            elif role == "user":
                label = "用户"
            elif role == "assistant":
                label = "助手"
            else:
                label = str(role)
            if len(content) > 500:
                content = content[:500] + "…"
            lines.append(f"- {label}: {content}")
        summary = "\n".join(lines)
        if len(summary) > self.max_chars:
            summary = "…[较早摘要已裁剪]\n" + summary[-self.max_chars :]
        return summary

