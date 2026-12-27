"""Ground model evidence in the original text, allowing only whitespace drift."""
import re


def evidence_scope(evidence, user_text):
    """Include the source clause so shortened evidence cannot hide qualifiers."""
    start = user_text.find(evidence)
    end = start + len(evidence)
    left, right = 0, len(user_text)
    for match in re.finditer(r'[，,。！？?!；;\n]', user_text):
        if match.end() <= start:
            left = match.end()
        elif match.start() >= end:
            right = match.end()
            break
    return user_text[left:right]


def ground_evidence(evidence, user_text):
    if not isinstance(evidence, str) or not evidence.strip():
        return None
    if evidence in user_text:
        return evidence
    positions = [index for index, char in enumerate(user_text) if not char.isspace()]
    compact = ''.join(user_text[index] for index in positions)
    needle = ''.join(char for char in evidence if not char.isspace())
    start = compact.find(needle)
    if start < 0:
        return None
    # Return the actual contiguous source, keeping its wording and qualifiers.
    return user_text[positions[start]:positions[start + len(needle) - 1] + 1]
