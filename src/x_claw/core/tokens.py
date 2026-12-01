"""Local request accounting with explicit tokenizer/estimate provenance."""
from __future__ import annotations

import json
import math
from functools import lru_cache
from typing import Sequence

from .models import Message


@lru_cache(maxsize=16)
def _encoding_for_model(model: str):
    try:
        import tiktoken
        return tiktoken.encoding_for_model(model) if model else tiktoken.get_encoding('cl100k_base')
    except (ImportError, KeyError, OSError):
        return None


class TokenCounter:
    def __init__(self, model: str = "", *, encoding=None) -> None:
        self.encoding = encoding
        self.estimated = False
        if encoding is None and model.startswith(('gpt-', 'o1', 'o3', 'o4')):
            self.encoding = _encoding_for_model(model)
        if self.encoding is None:
            self.encoding = _encoding_for_model('')
            self.estimated = True
        if self.encoding:
            suffix = '*1.25-estimate' if self.estimated else '+framing-estimate'
            self.method = f'tiktoken:{self.encoding.name}{suffix}'
        else:
            self.method = 'conservative-utf8-bytes'

    def text(self, value: str) -> int:
        if self.encoding:
            count = len(self.encoding.encode(value, disallowed_special=()))
            return math.ceil(count * 1.25) if self.estimated else count
        return len(value.encode('utf-8'))

    def request(self, messages: Sequence[Message], tools=()) -> int:
        # Include protocol framing, names, call IDs, arguments and tool schemas.
        total = 3
        for message in messages:
            total += 8 + self.text(message.role) + self.text(message.content or '')
            total += self.text(message.name or '') + self.text(message.tool_call_id or '')
            if message.tool_calls:
                total += self.text(json.dumps([{'id': c.id, 'name': c.name, 'arguments': c.arguments} for c in message.tool_calls], ensure_ascii=False))
        if tools:
            wire_tools = [{'type': 'function', 'function': {
                'name': tool['name'], 'description': tool.get('description', ''),
                'parameters': tool.get('input_schema', {}),
            }} for tool in tools]
            total += 16 + self.text(json.dumps(wire_tools, ensure_ascii=False, default=str))
        return total
