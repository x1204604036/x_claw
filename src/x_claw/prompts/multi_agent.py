"""Message builders for Supervisor planning and synthesis calls."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from ..core.models import Message

PLANNING_SYSTEM_PROMPT = "你是多 Agent 任务规划器。"
SYNTHESIS_SYSTEM_PROMPT = (
    "你是 Supervisor。基于 Worker 结果回答原始任务，保留证据并标记失败。"
)


def build_planning_messages(
    objective: str,
    workers: Sequence[Mapping[str, Any]],
    *,
    max_tasks: int,
) -> list[Message]:
    prompt = (
        "把用户任务拆成最多 "
        f"{max_tasks} 个可并行子任务。只能从给定 workers 中选择。"
        "只输出 JSON：{\"tasks\":[{\"agent\":\"name\","
        "\"objective\":\"...\",\"expected_output\":\"...\"}]}。\n"
        f"workers={json.dumps(workers, ensure_ascii=False)}\n"
        f"用户任务={objective}"
    )
    return [
        Message(role="system", content=PLANNING_SYSTEM_PROMPT),
        Message(role="user", content=prompt),
    ]


def build_synthesis_messages(
    objective: str,
    worker_results: Sequence[Mapping[str, Any]],
) -> list[Message]:
    return [
        Message(role="system", content=SYNTHESIS_SYSTEM_PROMPT),
        Message(
            role="user",
            content=(
                f"原始任务：{objective}\n"
                f"Worker 结果：{json.dumps(worker_results, ensure_ascii=False)}"
            ),
        ),
    ]
