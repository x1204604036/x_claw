"""Bound model-facing tool previews without corrupting JSON or source records."""
import copy
import json

MINIMAL_RESULT = '{"truncated":true}'
MIN_RESULT_BYTES = len(MINIMAL_RESULT.encode('utf-8'))


def completed_rounds(messages):
    """Locate adjacent, complete call/result blocks, including parallel calls.

    Never classify incomplete or malformed exchanges as safe to evict. User
    messages and standalone assistant text are not part of a tool round.
    """
    rounds = []
    index = 0
    while index < len(messages):
        start = index
        message = messages[index]
        calls = message.get('tool_calls') if message.get('role') == 'assistant' else None
        index += 1
        if not isinstance(calls, list) or not calls:
            continue
        ids = [call.get('id') if isinstance(call, dict) else None for call in calls]
        if any(not isinstance(value, str) or not value for value in ids) or len(set(ids)) != len(ids):
            continue
        while index < len(messages) and messages[index].get('role') == 'tool':
            index += 1
        results = [messages[i].get('tool_call_id') for i in range(start + 1, index)]
        if len(results) == len(ids) and all(isinstance(value, str) for value in results) and set(results) == set(ids):
            rounds.append(list(range(start, index)))
    return rounds


def clip(value: str, limit: int) -> str:
    if limit < MIN_RESULT_BYTES:
        raise ValueError(f'Tool preview limit must be at least {MIN_RESULT_BYTES} bytes')
    if len(value.encode('utf-8')) <= limit:
        return value
    # Both plain text and JSON can reach the same valid, explicit minimum.
    if limit < len(json.dumps({'truncated': True, 'preview': ''}).encode('utf-8')):
        return MINIMAL_RESULT
    try:
        parsed = json.loads(value)
    except ValueError:
        marker = '\n[工具结果已截断]'
        return value.encode('utf-8')[:max(0, limit - len(marker.encode('utf-8')))].decode('utf-8', errors='ignore') + marker
    encode = lambda data: json.dumps(data, ensure_ascii=False)
    # Search and extract have known structures. Keep URL/title metadata until
    # all body excerpts are exhausted, then drop the lowest ranked results.
    if isinstance(parsed, dict) and ('results' in parsed or 'url' in parsed and 'content' in parsed):
        data = copy.deepcopy(parsed)
        data['truncated'] = True
        rows = data.get('results', [data])
        if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
            floor = 80
            while len(encode(data).encode('utf-8')) > limit:
                bodies = [row for row in rows if isinstance(row.get('content'), str) and len(row['content']) > floor]
                if bodies:
                    row = max(bodies, key=lambda item: len(item['content']))
                    row['content'] = row['content'][:max(floor, len(row['content']) // 2)]
                    continue
                titles = [row for row in rows if isinstance(row.get('title'), str) and len(row['title']) > floor]
                if titles:
                    row = max(titles, key=lambda item: len(item['title']))
                    row['title'] = row['title'][:max(floor, len(row['title']) // 2)]
                    continue
                if 'results' in data and len(data['results']) > 1:
                    data['results'].pop()
                    continue
                if rows and isinstance(rows[0].get('content'), str) and rows[0]['content']:
                    rows[0]['content'] = rows[0]['content'][:len(rows[0]['content']) // 2]
                    continue
                break
            if len(encode(data).encode('utf-8')) <= limit:
                return encode(data)
    # Unknown JSON, or source metadata alone that cannot fit: an explicit
    # preview wrapper, never a partial document presented as a complete result.
    data = {'truncated': True, 'preview': ''}
    low, high = 0, len(value)
    while low < high:
        mid = (low + high + 1) // 2
        data['preview'] = value[:mid]
        if len(encode(data).encode('utf-8')) <= limit:
            low = mid
        else:
            high = mid - 1
    data['preview'] = value[:low]
    return encode(data)
