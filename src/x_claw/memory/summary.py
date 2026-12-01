from __future__ import annotations

import json
from typing import Any, Sequence


class ExtractiveSummarizer:
    """Bounded structured checkpoint; excerpts are evidence, not inferred facts."""

    method = "structured-extractive-v2"
    fields = ('goal', 'facts', 'decisions', 'constraints', 'open_loops', 'artifacts')

    def __init__(self, *, max_chars: int = 4000) -> None:
        self.max_chars = max_chars

    def summarize(
        self,
        rows: Sequence[dict[str, Any]],
        *,
        previous_summary: str | None = None,
    ) -> str:
        state = {field: [] for field in self.fields}
        state['covered_through_message_id'] = 0
        if previous_summary:
            try:
                previous = json.loads(previous_summary)
                for field in self.fields:
                    state[field] = list(previous.get(field, []))
                state['covered_through_message_id'] = int(previous.get('covered_through_message_id', 0))
            except (ValueError, TypeError, AttributeError):
                state['facts'].append({'text': previous_summary[:500], 'source_message_ids': [], 'role': 'legacy_summary'})
        for row in rows:
            mid = int(row.get('id', 0))
            state['covered_through_message_id'] = max(mid, state['covered_through_message_id'])
            content = (row.get("content") or "").strip()
            if not content:
                continue
            role = row.get("role", "unknown")
            field = 'facts'
            if role == 'user':
                if any(w in content for w in ('必须', '不要', '不能', '约束')):
                    field = 'constraints'
                elif any(w in content for w in ('决定', '就用', '确定采用')):
                    field = 'decisions'
                elif any(w in content for w in ('待办', '还需要', '未完成')):
                    field = 'open_loops'
                else:
                    field = 'goal'
            elif role == 'tool':
                field = 'artifacts'
            state[field].append({'text': content[:500], 'source_message_ids': [mid] if mid else [], 'role': role})
        render = lambda: json.dumps(state, ensure_ascii=False, separators=(',', ':'))
        while len(render()) > self.max_chars:
            populated = [field for field in self.fields if state[field]]
            if not populated:
                raise ValueError('summary_max_chars 太小，无法保存结构化摘要')
            field = max(populated, key=lambda f: len(json.dumps(state[f], ensure_ascii=False)))
            if len(state[field]) == 1 and len(state[field][0]['text']) > 40:
                state[field][0]['text'] = state[field][0]['text'][:len(state[field][0]['text']) // 2]
            else:
                state[field].pop(0)
        return render()

