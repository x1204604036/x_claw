from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Sequence

from .models import Message


@dataclass(frozen=True, slots=True)
class ContextSelection:
    messages: list[Message]
    loaded_count: int
    selected_count: int
    dropped_count: int
    estimated_tokens: int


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
        if message.role == "user" and current:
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
