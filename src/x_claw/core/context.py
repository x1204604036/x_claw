from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from typing import Sequence

from .models import Message
from .tokens import TokenCounter


@dataclass(frozen=True, slots=True)
class ContextSelection:
    messages: list[Message]
    loaded_count: int
    selected_count: int
    dropped_count: int
    estimated_tokens: int


@dataclass(frozen=True, slots=True)
class CompactionResult:
    messages: list[Message]
    loaded_count: int
    selected_count: int
    dropped_count: int
    estimated_tokens: int
    trimmed_tool_results: int
    reason: str


class ContextCompactor:
    """Compact model context in a visible order: tool results, then old turns."""

    def __init__(
        self,
        *,
        max_messages: int = 40,
        max_tokens: int = 12000,
        max_tool_result_chars: int = 4000,
        token_counter: TokenCounter | None = None,
    ) -> None:
        if max_tool_result_chars < 1:
            raise ValueError("工具结果压缩长度必须大于 0")
        self.max_messages = max_messages
        self.max_tokens = max_tokens
        self.max_tool_result_chars = max_tool_result_chars
        self.token_counter = token_counter or TokenCounter()

    def plan(self, messages: Sequence[Message], *, tools=(), reason: str = 'preflight') -> CompactionResult:
        """Budget the fully rendered input without splitting the current tool turn."""
        selected, trimmed = self._trim_tool_results(messages)
        system = selected[:1] if selected and selected[0].role == 'system' else []
        groups = _group_turns(selected[len(system):])
        count = lambda: self.token_counter.request([*system, *(m for g in groups for m in g)], tools)
        while len(groups) > 1 and (count() > self.max_tokens or len(system) + sum(map(len, groups)) > self.max_messages):
            groups.pop(0)
        # The current turn cannot be dropped. Shorten tool results further first.
        while count() > self.max_tokens:
            tool_messages = [m for g in groups for m in g if m.role == 'tool' and len(m.content or '') > 80]
            if not tool_messages:
                raise ValueError('上下文预算不足：系统提示、工具定义或当前完整轮次超过可用 Token')
            target = max(tool_messages, key=lambda m: len(m.content or ''))
            replacement = replace(target, content=(target.content or '')[: max(40, len(target.content or '') // 2)] + '…[compacted]')
            for group in groups:
                for index, item in enumerate(group):
                    if item is target:
                        group[index] = replacement
            trimmed += 1
        result = [*system, *(m for g in groups for m in g)]
        return CompactionResult(result, len(messages), len(result), len(messages) - len(result), count(), trimmed, reason)

    def compact(
        self,
        history: Sequence[Message],
        *,
        current_query: str = "",
        reason: str = "threshold",
    ) -> CompactionResult:
        compacted, trimmed_tool_results = self._trim_tool_results(history)
        system_message = (
            compacted[0] if compacted and compacted[0].role == "system" else None
        )
        conversation = compacted[1:] if system_message is not None else compacted
        reserved_messages = 1 if system_message is not None else 0
        reserved_tokens = (
            estimate_message_tokens(system_message) if system_message is not None else 0
        )
        selection = ContextWindow(
            max_messages=max(1, self.max_messages - reserved_messages),
            max_tokens=max(1, self.max_tokens - reserved_tokens),
        ).select(conversation, current_query=current_query)
        selected = list(selection.messages)
        if system_message is not None:
            selected.insert(0, system_message)
        return CompactionResult(
            messages=selected,
            loaded_count=len(history),
            selected_count=len(selected),
            dropped_count=len(history) - len(selected),
            estimated_tokens=sum(estimate_message_tokens(item) for item in selected)
            + estimate_text_tokens(current_query)
            + 16,
            trimmed_tool_results=trimmed_tool_results,
            reason=reason,
        )

    def _trim_tool_results(
        self,
        history: Sequence[Message],
    ) -> tuple[list[Message], int]:
        compacted: list[Message] = []
        trimmed = 0
        for message in history:
            content = message.content or ""
            if message.role != "tool" or len(content) <= self.max_tool_result_chars:
                compacted.append(message)
                continue
            try:
                existing = json.loads(content)
            except (ValueError, TypeError):
                existing = None
            if isinstance(existing, dict) and existing.get('tool_result_compacted') is True:
                compacted.append(message)
                continue
            trimmed += 1
            marker = json.dumps(
                {
                    "tool_result_compacted": True,
                    "original_chars": len(content),
                    "content": content[: self.max_tool_result_chars],
                },
                ensure_ascii=False,
            )
            compacted.append(replace(message, content=marker))
        return compacted, trimmed


class ContextWindow:
    """按完整用户轮次选取最近历史，避免切断 tool call/result 关系。"""

    def __init__(self, *, max_messages: int = 40, max_tokens: int = 12000) -> None:
        if max_messages < 1 or max_tokens < 1:
            raise ValueError("上下文限制必须大于 0")
        self.max_messages = max_messages
        self.max_tokens = max_tokens

    def select(
        self,
        history: Sequence[Message],
        *,
        current_query: str = "",
    ) -> ContextSelection:
        groups = _group_turns(history)
        query_reserve = estimate_text_tokens(current_query) + 16
        available_tokens = max(1, self.max_tokens - query_reserve)
        selected_groups: list[list[Message]] = []
        selected_messages = 0
        selected_tokens = 0

        for group in reversed(groups):
            group_tokens = sum(estimate_message_tokens(message) for message in group)
            exceeds_messages = selected_messages + len(group) > self.max_messages
            exceeds_tokens = selected_tokens + group_tokens > available_tokens
            if selected_groups and (exceeds_messages or exceeds_tokens):
                break
            # 最新一轮即使单独超过预算也整体保留，不能产生孤立的 tool result。
            selected_groups.append(group)
            selected_messages += len(group)
            selected_tokens += group_tokens
            if selected_tokens >= available_tokens:
                break

        selected = [
            message
            for group in reversed(selected_groups)
            for message in group
        ]
        return ContextSelection(
            messages=selected,
            loaded_count=len(history),
            selected_count=len(selected),
            dropped_count=len(history) - len(selected),
            estimated_tokens=selected_tokens + query_reserve,
        )


def _group_turns(messages: Sequence[Message]) -> list[list[Message]]:
    groups: list[list[Message]] = []
    current: list[Message] = []
    for message in messages:
        if message.role == "user" and current and not (message.content or '').startswith('[steer] '):
            groups.append(current)
            current = []
        current.append(message)
    if current:
        groups.append(current)
    return groups


def estimate_message_tokens(message: Message) -> int:
    content_tokens = estimate_text_tokens(message.content or "")
    tool_tokens = estimate_text_tokens(
        json.dumps(
            [
                {"id": call.id, "name": call.name, "arguments": call.arguments}
                for call in message.tool_calls
            ],
            ensure_ascii=False,
            default=str,
        )
    )
    return 4 + content_tokens + tool_tokens


def estimate_text_tokens(text: str) -> int:
    chinese = sum(1 for char in text if "\u4e00" <= char <= "\u9fff")
    other = len(text) - chinese
    return chinese + math.ceil(other / 4)
