"""Deterministic short-term recall and conservative model input budget."""
import json
import re
import time
from typing import Any

from x_claw.config.settings import Settings, ModelConfig
from x_claw.prompts.renderer import DEFAULT_RENDERER, PromptRenderer
from x_claw.persona.schema import prompt_text, covered_by_profile
from x_claw.context import tokens
from x_claw.context.tool_results import clip, completed_rounds, MIN_RESULT_BYTES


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

    def estimate(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], model: ModelConfig | None = None) -> int:
        return tokens.estimate(messages, tools, model)

    def input_budget(self, model: ModelConfig) -> int:
        return int(model.context_window_tokens * 0.8) - model.max_output_tokens

    def fit(self, groups: list[list[dict[str, Any]]], current: list[dict[str, Any]], tools: list[dict[str, Any]], model: ModelConfig, *, memories: list[dict[str, Any]] | None = None, memory_diagnostics: dict[str, Any] | None = None, skills: list[dict[str, Any]] | None = None, skill_diagnostics: dict[str, Any] | None = None, persona: dict[str, Any] | None = None, budget_diagnostics: dict[str, Any] | None = None, truncate_tools: bool = True, task_context: str = '', task_instruction: str = '') -> tuple[list[dict[str, Any]], list[list[dict[str, Any]]]]:
        kept = groups[:]
        current = [dict(message) for message in current]
        tool_limits = {}
        original_sizes = {}
        originals = {}
        omitted = set()
        omitted_rounds = 0
        # Keep the latest completed round. Older rounds may be removed only
        # from the model-facing view; runtime checkpoints and the ledger stay intact.
        removable_rounds = completed_rounds(current)[:-1] if truncate_tools else []
        for index, message in enumerate(current):
            if truncate_tools and message.get('role') == 'tool' and isinstance(message.get('content'), str):
                originals[index] = message['content']
                original_sizes[index] = len(message['content'].encode('utf-8'))
                tool_limits[index] = min(original_sizes[index], self.settings.max_tool_result_bytes)
                if original_sizes[index] > tool_limits[index]:
                    message['content'] = clip(originals[index], tool_limits[index])
        initial_estimate = None
        system = {"role": "system", "content": self.prompts.render("system", search_enabled=any(t.get("function", {}).get("name") == "web_search" for t in tools), knowledge_enabled=self.settings.knowledge.enabled or any(t.get("function", {}).get("name") == "knowledge_search" for t in tools), task_enabled=bool(task_context))}
        base_system = task_instruction or system["content"]
        task_view = None
        if task_context:
            task_view = json.loads(task_context)
            task_limit = max(256, int(self.input_budget(model) * .25))
            def task_text():
                return '\n[任务状态]\n' + json.dumps(task_view, ensure_ascii=False, separators=(',', ':'))
            def shrink_task():
                bodies = [e for e in task_view.get('evidence', []) if e.get('excerpt')]
                if bodies:
                    longest = max(bodies, key=lambda e: len(e['excerpt']))
                    longest['excerpt'] = longest['excerpt'][:len(longest['excerpt']) // 2]
                elif any('arguments' in a for a in task_view.get('attempted_actions', [])):
                    for action in task_view['attempted_actions']:
                        if 'arguments' in action:
                            action['summary'] = json.dumps(action.pop('arguments'), ensure_ascii=False)[:100]
                elif task_view.get('assumptions'):
                    task_view['assumptions'].pop()
                    task_view['plan_summary_truncated'] = True
                elif any(len(task_view.get(key, [])) > 1 for key in ('deliverables', 'constraints')):
                    # These are generated planning notes, not the user's
                    # original instructions (which stay in current). Keep a
                    # compact working summary; checkpoints retain the full plan.
                    key = max(('deliverables', 'constraints'), key=lambda k: len(task_view.get(k, [])))
                    task_view[key].pop()
                    task_view['plan_summary_truncated'] = True
                elif any(len(text) > 24 for key in ('deliverables', 'constraints') for text in task_view.get(key, [])):
                    for key in ('deliverables', 'constraints'):
                        task_view[key] = [text[:max(24, len(text) // 2)] for text in task_view.get(key, [])]
                    task_view['plan_summary_truncated'] = True
                elif len(task_view.get('candidate', '')) > 200:
                    task_view['candidate'] = task_view['candidate'][:200]
                    task_view['candidate_truncated'] = True
                elif any(len(g.get('question', '')) > 80 for g in task_view.get('gaps', [])):
                    for gap in task_view['gaps']:
                        gap['question'] = gap['question'][:80]
                elif len(task_view.get('goal', '')) > 160:
                    task_view['goal'] = task_view['goal'][:160]
                else:
                    return False
                return True
            while self.estimate([{'role': 'system', 'content': task_text()}], [], model) > task_limit:
                if not shrink_task():
                    break
        if persona is not None:
            profile = prompt_text(persona, self.prompts)
            if self.estimate([{'role': 'system', 'content': profile}], [], model) > int(self.input_budget(model) * self.settings.persona_budget_ratio):
                raise ContextTooLong('Persona exceeds its model input budget')
            base_system += '\n\n' + profile
        skill_items, skill_excluded = [], []
        skill_budget = max(0, int(self.input_budget(model) * self.settings.skill_budget_ratio))
        def skill_message(items):
            return self.prompts.render("skill_context", skills=items) if items else ""
        for skill in skills or []:
            if self.estimate([{"role": "system", "content": skill_message([*skill_items, skill])}], [], model) <= skill_budget:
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
            if self.estimate([candidate], [], model) <= memory_budget:
                memory_lines.append(line)
                memory_items.append(memory)
            else:
                excluded.append({"id": memory.get("id"), "reason": "memory_budget"})
        query_terms = terms(str(current[0].get("content", ""))) if current else set()
        while True:
            system["content"] = base_system + (task_text() if task_view is not None else '') + ("\n\n" + skill_message(skill_items) if skill_items else "")
            if omitted_rounds:
                system['content'] += (
                    f'\n\n[Context budget: {omitted_rounds} earlier completed tool rounds omitted.] '
                    'Their full records remain in run evidence. Do not invent omitted facts '
                    'or repeat state-changing operations merely to restore omitted context.'
                )
            memory_message = [{"role": "user", "content": self.prompts.render("memory_profile", memories_json=json.dumps(memory_lines, ensure_ascii=False))}] if memory_lines else []
            current_view = [message for i, message in enumerate(current) if i not in omitted]
            messages = [system, *memory_message, *(message for group in kept for message in group), *current_view]
            estimated = self.estimate(messages, tools, model)
            if initial_estimate is None:
                initial_estimate = estimated
            if budget_diagnostics is not None:
                budget_diagnostics.update({'method': tokens.method(model), 'input_budget': self.input_budget(model),
                    'estimated_before': initial_estimate, 'estimated_after': estimated,
                    'dropped_groups': len(groups) - len(kept),
                    'omitted_tool_rounds': omitted_rounds,
                    'omitted_tool_calls': sum(i in omitted for i in originals),
                    'system_tokens': self.estimate([system], [], model),
                    'tool_schema_tokens': self.estimate([], tools, model),
                    'current_tokens': self.estimate(current_view, [], model),
                    'tool_results': [{'tool_call_id': current[i].get('tool_call_id'), 'original_bytes': original_sizes[i],
                        'sent_bytes': 0 if i in omitted else len(current[i]['content'].encode('utf-8')),
                        'omitted': i in omitted} for i in originals]})
            if estimated <= self.input_budget(model):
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
            elif removable_rounds:
                omitted.update(removable_rounds.pop(0))
                omitted_rounds += 1
                for index in list(tool_limits):
                    if index in omitted:
                        del tool_limits[index]
            elif task_view is not None and shrink_task():
                # Task summaries share the actual remaining budget with schemas
                # and results. Preserve gap/evidence identities, shrink text.
                pass
            elif any(limit > MIN_RESULT_BYTES for limit in tool_limits.values()):
                # Share space across results, giving newer results greater weight.
                candidates = [i for i, limit in tool_limits.items() if limit > MIN_RESULT_BYTES]
                order = list(tool_limits)
                index = max(candidates, key=lambda i: tool_limits[i] / (1 + 0.25 * order.index(i)))
                tool_limits[index] = max(MIN_RESULT_BYTES, tool_limits[index] // 2)
                current[index]['content'] = clip(originals[index], tool_limits[index])
            else:
                raise ContextTooLong(f"Current request and tool messages exceed the model context budget: budget={self.input_budget(model)}, estimated={estimated}; essential input cannot fit")

    def clip_tool_result(self, value: str) -> str:
        return clip(value, self.settings.max_tool_result_bytes)
