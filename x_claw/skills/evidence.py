"""Bounded, redacted execution previews that preserve valid JSON."""
import json

from x_claw.observability.tracing import safe_data, safe_text


def execution_previews(calls):
    previews = []
    for call in calls[:12]:
        if not isinstance(call, dict):
            continue
        preview = safe_data({key: call[key] for key in ("name", "arguments", "status") if key in call})
        try:
            result = safe_data(json.loads(call.get("result", "null")))
        except (ValueError, TypeError):
            result = {"error": "invalid result JSON"}
        encoded = json.dumps(result, ensure_ascii=False)
        if len(encoded.encode("utf-8")) > 2000:
            encoded = json.dumps({"preview": safe_text(encoded, 500), "truncated": True}, ensure_ascii=False)
        preview["result"] = encoded
        preview["result_is_preview"] = True
        previews.append(preview)
    if len(calls) > 12:
        previews.append({"status": "omitted", "reason": "too_many_tool_calls"})
    return previews
