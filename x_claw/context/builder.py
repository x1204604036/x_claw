"""Deterministic short-term recall and conservative model input budget."""
import json
import re
import time
from typing import Any

from x_claw.config.settings import Settings, ModelConfig
from x_claw.prompts.renderer import DEFAULT_RENDERER, PromptRenderer
from x_claw.persona.schema import prompt_text, covered_by_profile


class ContextTooLong(Exception):
    pass


def terms(value: str) -> set[str]:
    words = set(re.findall(r"[a-zA-Z0-9_]+", value.lower()))
    for sequence in re.findall(r"[\u3400-\u9fff]+", value):
        words.update(sequence[index:index + 2] for index in range(len(sequence) - 1))
    return words


class ContextBuilder:
    def __init__(self, settings: Settings, prompts: PromptRenderer | None = None):
        self.settings = settings
        self.prompts = prompts or DEFAULT_RENDERER

    def relevance(self, query: str, turn: dict[str, Any]) -> float:
        query_terms = terms(query)
        found = terms(turn["user_text"] + " " + turn["assistant_text"])
        return len(query_terms & found) / len(query_terms) if query_terms else 0.0

    def score(self, query: str, turn: dict[str, Any], now: float) -> float:
        days = max(0, (now - turn["created_at"]) / 86400)
        return 0.8 * self.relevance(query, turn) + 0.2 / (1 + days)

    def select(self, query: str, turns: list[dict[str, Any]], last_active_at: float, now: float | None = None) -> tuple[list[dict[str, Any]], bool]:
        now = time.time() if now is None else now
        expired = now - last_active_at > self.settings.active_timeout_hours * 3600
        recent = turns[-self.settings.recent_turns:]
        old = turns[:-self.settings.recent_turns]
        scored = []
        for turn in (turns if expired else old):
            if self.relevance(query, turn) < self.settings.min_relevance:
                continue
            scored.append((self.score(query, turn, now), turn))
        scored.sort(key=lambda item: item[0], reverse=True)
        matched = [turn for _, turn in scored[:self.settings.max_recalled_turns]]
        if expired:
            if not matched and ("继续上次" in query or "接着上次" in query):
                matched = recent
            selected = matched
        else:
            selected = recent + [turn for turn in matched if turn not in recent]
        return sorted(selected, key=lambda turn: turn["seq"]), expired

    def groups(self, turns: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
        return [[{"role": "user", "content": turn["user_text"]}, {"role": "assistant", "content": turn["assistant_text"]}] for turn in turns]

    def estimate(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> int:
        return len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) + len(json.dumps(tools, ensure_ascii=False).encode("utf-8")) + 32 * len(messages)

    def input_budget(self, model: ModelConfig) -> int:
        return int(model.context_window_tokens * 0.8) - model.max_output_tokens

    def fit(self, groups: list[list[dict[str, Any]]], current: list[dict[str, Any]], tools: list[dict[str, Any]], model: ModelConfig, *, memories: list[dict[str, Any]] | None = None, memory_diagnostics: dict[str, Any] | None = None, skills: list[dict[str, Any]] | None = None, skill_diagnostics: dict[str, Any] | None = None, persona: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], list[list[dict[str, Any]]]]:
        kept = groups[:]
        system = {"role": "system", "content": self.prompts.render("system", search_enabled=any(t.get("function", {}).get("name") == "web_search" for t in tools))}
        base_system = system["content"]
        if persona is not None:
            profile = prompt_text(persona, self.prompts)
            if len(profile.encode('utf-8')) + 64 > int(self.input_budget(model) * self.settings.persona_budget_ratio):
                raise ContextTooLong('Persona exceeds its model input budget')
            base_system += '\n\n' + profile
        skill_items, skill_excluded = [], []
        skill_budget = max(0, int(self.input_budget(model) * self.settings.skill_budget_ratio))
        def skill_message(items):
            return self.prompts.render("skill_context", skills=items) if items else ""
        for skill in skills or []:
            if self.estimate([{"role": "system", "content": skill_message([*skill_items, skill])}], []) <= skill_budget:
                skill_items.append(skill)
            else:
                skill_excluded.append({"id": skill["id"], "reason": "skill_budget"})
        memory_lines = []
        memory_items = []
        excluded = []
        memory_budget = max(0, int(self.input_budget(model) * 0.15))
        for memory in memories or []:
            if persona is not None and covered_by_profile(memory, persona):
                excluded.append({'id': memory.get('id'), 'reason': 'covered_by_profile'})
                continue
            line = str(memory["content"])
            candidate = {"role": "user", "content": self.prompts.render("memory_profile", memories_json=json.dumps([*memory_lines, line], ensure_ascii=False))}
            if self.estimate([candidate], []) <= memory_budget:
                memory_lines.append(line)
                memory_items.append(memory)
            else:
                excluded.append({"id": memory.get("id"), "reason": "memory_budget"})
        query_terms = terms(str(current[0].get("content", ""))) if current else set()
        while True:
            system["content"] = base_system + ("\n\n" + skill_message(skill_items) if skill_items else "")
            memory_message = [{"role": "user", "content": self.prompts.render("memory_profile", memories_json=json.dumps(memory_lines, ensure_ascii=False))}] if memory_lines else []
            messages = [system, *memory_message, *(message for group in kept for message in group), *current]
            if self.estimate(messages, tools) <= self.input_budget(model):
                if skill_diagnostics is not None:
                    skill_diagnostics.update({"recalled_ids": [item["id"] for item in skills or []],
                                              "injected_ids": [item["id"] for item in skill_items], "excluded": skill_excluded})
                if memory_diagnostics is not None:
                    memory_diagnostics.update({"recalled_ids": [item.get("id") for item in memories or []],
                                               "injected_ids": [item.get("id") for item in memory_items],
                                               "excluded": excluded})
                return messages, kept
            def priority(group: list[dict[str, Any]]) -> float:
                found = terms(" ".join(str(message.get("content", "")) for message in group))
                return len(query_terms & found) / len(query_terms) if query_terms else 0.0
            remove_index = min(range(len(kept)), key=lambda index: (priority(kept[index]), index)) if kept else None
            weakest_memory = min(range(len(memory_items)), key=lambda index: memory_items[index].get("priority", 0)) if memory_items else None
            if weakest_memory is not None and (remove_index is None or memory_items[weakest_memory].get("priority", 0) <= priority(kept[remove_index])):
                removed = memory_items.pop(weakest_memory)
                memory_lines.pop(weakest_memory)
                excluded.append({"id": removed.get("id"), "reason": "context_budget"})
            elif remove_index is not None:
                kept.pop(remove_index)
            elif skill_items:
                removed = skill_items.pop()
                skill_excluded.append({"id": removed["id"], "reason": "context_budget"})
            else:
                raise ContextTooLong("Current request and tool messages exceed the model context budget")

    def clip_tool_result(self, value: str) -> str:
        limit = self.settings.max_tool_result_bytes
        encoded = value.encode("utf-8")
        if len(encoded) <= limit:
            return value
        marker = "\n[工具结果已截断]"
        prefix = encoded[:limit - len(marker.encode("utf-8"))].decode("utf-8", errors="ignore")
        return prefix + marker
