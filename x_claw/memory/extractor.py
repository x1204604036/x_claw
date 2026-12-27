"""Extract grounded, structured memories with the selected chat model."""
import asyncio
import json
import re
from typing import Any

from x_claw.config.settings import ModelConfig
from x_claw.context.builder import ContextBuilder
from x_claw.context.evidence import ground_evidence
from x_claw.models.client import ModelRegistry
from x_claw.prompts.renderer import PromptRenderer


class MemoryExtractor:
    def __init__(self, models: ModelRegistry, context: ContextBuilder, prompts: PromptRenderer, timeout_seconds: float):
        self.models = models
        self.context = context
        self.prompts = prompts
        self.timeout_seconds = timeout_seconds

    async def extract(self, model: str, config: ModelConfig, user_text: str, existing: list[dict[str, Any]], *, diagnostics: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        # Temporal requests are kept in conversation history, never broadened into permanent preferences.
        if re.search(r"今天|明天|今晚|本次|这次|这一次|下周|本周|这周|下个月|本月|这份|这篇|这封|仅限|暂时|\b(today|tomorrow|tonight|this time|next week|this week|temporarily)\b", user_text, re.I):
            if diagnostics is not None:
                diagnostics["skip_reason"] = "temporary_scope"
            return []
        known = [{"id": item.get("id"), "category": item["category"], "key": item["memory_key"],
                  "content": item["content"], "scope": item.get("scope", "personal"),
                  "protected": bool(item.get("manual") or item.get("deleted"))} for item in existing[:20]]
        system = {"role": "system", "content": self.prompts.render("memory_extract_system")}
        while True:
            user = {"role": "user", "content": self.prompts.render(
                "memory_extract_user", user_text=user_text, existing_json=json.dumps(known, ensure_ascii=False))}
            messages = [system, user]
            if self.context.estimate(messages, [], config) <= self.context.input_budget(config):
                break
            if not known:
                if diagnostics is not None:
                    diagnostics["skip_reason"] = "input_budget"
                return []
            known.pop()
        async with asyncio.timeout(self.timeout_seconds):
            options = {"response_format": {"type": "json_object"}, "reasoning_effort": "none"} if model == "ollama" else {}
            answer = await self.models.chat(model, messages, **options)
        content = answer.get("content")
        if not isinstance(content, str):
            raise ValueError("Memory extraction response is not text")
        raw = content.strip()
        if raw.startswith("```json") and raw.endswith("```"):
            raw = raw[7:-3].strip()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError("Memory extraction response is not JSON") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("memories"), list):
            raise ValueError("Memory extraction response has no memories list")
        return self.validate(payload, user_text, existing, known, diagnostics=diagnostics)

    @staticmethod
    def validate(payload, user_text, existing, known, *, diagnostics=None):
        result = []
        supplied_ids = {entry["id"] for entry in known if entry["id"]}
        known_by_id = {item["id"]: item for item in existing if item.get("id") in supplied_ids}
        seen = set()
        for item in payload["memories"][:4]:
            if not isinstance(item, dict):
                continue
            category, key, fact, evidence = (item.get(field) for field in ("category", "key", "content", "evidence"))
            if not all(isinstance(value, str) for value in (category, key, fact, evidence)):
                continue
            category, key, fact, evidence = (value.strip() for value in (category, key, fact, evidence))
            if category not in {"fact", "preference", "goal"} or not key or not fact or not evidence:
                continue
            evidence = ground_evidence(evidence, user_text)
            if len(key) > 100 or len(fact) > 2000 or evidence is None:
                continue
            scope = item.get("scope", "personal")
            if not isinstance(scope, str) or scope not in {"personal", "project", "global"} or (scope == "global" and category != "preference"):
                continue
            target = item.get("target_memory_id")
            if target is not None and (not isinstance(target, str) or target not in known_by_id):
                continue
            if target:
                previous = known_by_id[target]
                category, key = previous["category"], previous["memory_key"]
            else:
                # Legacy model outputs can omit target IDs: still attach the observed version.
                target = next((entry["id"] for entry in known if entry["category"] == category and entry["key"] == key and entry["id"]), None)
            identity = (category, key)
            if identity in seen:
                continue
            seen.add(identity)
            result.append({"category": category, "key": key, "content": fact, "evidence": evidence,
                           "scope": scope, "target_memory_id": target,
                           "expected_version": known_by_id[target]["version"] if target else None})
        if diagnostics is not None:
            diagnostics.update({"accepted_candidates": len(result), "rejected_candidates": len(payload["memories"][:4]) - len(result)})
        return result
