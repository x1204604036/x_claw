"""Project persisted and live Agent events into one safe UI contract."""

from __future__ import annotations

import json
from typing import Any

from ...core.events import EventType


class TraceProjector:
    def project(
        self,
        event_type: str | EventType,
        payload: dict[str, Any],
        *,
        step: int | None,
        run_id: str | None = None,
    ) -> dict[str, Any] | None:
        event = event_type.value if isinstance(event_type, EventType) else event_type
        safe_payload = dict(payload)
        for key in ("arguments", "result", "model_content"):
            if key in safe_payload:
                safe_payload[key] = compact_value(safe_payload[key])
        presentation = self._presentation(event, safe_payload, step)
        if presentation is None:
            return None
        title, kind, details = presentation
        projected = {
            "event": event,
            "step": step,
            "payload": safe_payload,
            "title": title,
            "kind": kind,
            "details": details,
        }
        if run_id is not None:
            projected["run_id"] = run_id
        return projected

    def _presentation(
        self,
        event: str,
        payload: dict[str, Any],
        step: int | None,
    ) -> tuple[str, str, Any] | None:
        if event == EventType.TURN_STARTED:
            return "对话处理开始", "reasoning", None
        if event == EventType.TURN_ENDED:
            completed = payload.get("status") == "completed"
            title = (
                "对话处理完成"
                if completed
                else f"对话处理结束：{payload.get('status', 'unknown')}"
            )
            return title, "reasoning" if completed else "failed", None
        if event == EventType.STEP_STARTED:
            return f"Step {step or ''} 开始", "reasoning", None
        if event == EventType.STEP_ENDED:
            status = payload.get("status", "结束")
            kind = "failed" if status in {"failed", "cancelled"} else "reasoning"
            return (
                f"Step {step or ''} {status}",
                kind,
                {
                    "状态": status,
                    "工具调用": payload.get("tool_call_count", 0),
                    "耗时毫秒": payload.get("duration_ms"),
                },
            )
        if event == "intent.detected":
            return (
                f"识别意图：{payload.get('name', 'general')}，选择 "
                f"{payload.get('recommended_agent', '默认 Agent')}",
                "reasoning",
                {"原因": payload.get("reason")},
            )
        if event == "reasoning.summary":
            return payload.get("summary", "完成一个执行阶段"), "reasoning", None
        if event == "model.selected":
            return (
                f"选择模型 {payload.get('provider', '')}/{payload.get('model', '')}",
                "reasoning",
                {"来源": payload.get("source")},
            )
        if event == "agent.resolved":
            return (
                f"加载 Agent：{payload.get('name', '')}",
                "reasoning",
                {
                    "模型": "/".join(
                        part
                        for part in (payload.get("provider"), payload.get("model"))
                        if part
                    ),
                    "继承": payload.get("inherits_from", []),
                    "工具": payload.get("tools", []),
                    "技能": payload.get("skills", []),
                    "最大步数": payload.get("max_steps"),
                },
            )
        if event == "model.transition":
            return (
                f"模型降级：{payload.get('from_model', '')} → {payload.get('to_model', '')}",
                "failed",
                {"原因": payload.get("reason"), "尝试": payload.get("attempt")},
            )
        if event == "context.overflow.recovered":
            return "上下文已压缩并恢复模型调用", "reasoning", payload
        if event == "model.requested":
            return f"模型请求 Step {step or ''}", "reasoning", None
        if event == EventType.TOOL_STARTED:
            return (
                f"调用工具 {payload.get('name', '')}",
                "tool",
                {"参数": payload.get("arguments", {})},
            )
        if event == EventType.TOOL_COMPLETED:
            return (
                f"工具 {payload.get('name', '')} 已完成",
                "tool",
                {
                    "结果": payload.get("result"),
                    "耗时毫秒": payload.get("duration_ms"),
                },
            )
        if event == EventType.TOOL_FAILED:
            return (
                f"工具 {payload.get('name', '')} 执行失败："
                f"{payload.get('message') or payload.get('error') or '未知错误'}",
                "failed",
                None,
            )
        if event == EventType.TOOL_CANCELLED:
            return f"工具 {payload.get('name', '')} 已取消", "failed", None
        if event == EventType.TOOL_APPROVAL_GRANTED:
            return f"工具 {payload.get('name', '')} 已获批准", "tool", None
        if event == EventType.TOOL_APPROVAL_DENIED:
            return f"工具 {payload.get('name', '')} 未获批准", "failed", None
        if event == "agent.phase.changed":
            title = {
                "planning": "Supervisor 正在规划任务",
                "delegating": "正在分配 Worker",
                "worker_running": "Worker 正在执行",
                "synthesizing": "Supervisor 正在汇总",
            }.get(payload.get("phase"), f"Agent 阶段：{payload.get('phase', '')}")
            return title, "reasoning", None
        if event in {"agent.task.started", "agent.task.completed", "agent.task.failed"}:
            state = {
                "agent.task.started": "开始执行",
                "agent.task.completed": "已完成",
                "agent.task.failed": "执行失败",
            }[event]
            kind = "failed" if event.endswith("failed") else "tool"
            return f"Worker {payload.get('assigned_agent', '')} {state}", kind, None
        return None


trace_projector = TraceProjector()


def visible_trace(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    visible = []
    for event in events:
        projected = trace_projector.project(
            event["event_type"],
            event["payload"],
            step=event["step"],
        )
        if projected is not None:
            visible.append(projected)
    return visible


def compact_value(value: Any, limit: int = 800) -> Any:
    serialized = json.dumps(value, ensure_ascii=False, default=str)
    if len(serialized) <= limit:
        return value
    return serialized[:limit] + "…[已截断]"
