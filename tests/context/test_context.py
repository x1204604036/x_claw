import asyncio
import time
from dataclasses import replace

from tests.config.loader import load_test_settings
from x_claw.context.builder import ContextBuilder, ContextTooLong


async def check_context() -> None:
    settings = load_test_settings({})
    builder = ContextBuilder(settings)
    now = time.time()
    turns = [{"seq": index, "user_text": f"项目{index}的预算", "assistant_text": f"预算是{index}元", "created_at": now - index} for index in range(1, 9)]
    selected, expired = builder.select("项目1预算", turns, now - 60, now)
    assert not expired and 1 in [turn["seq"] for turn in selected]
    assert not builder.select("项目1预算", turns, now - 12 * 3600, now)[1]
    assert all(index in [turn["seq"] for turn in selected] for index in range(3, 9))
    selected, expired = builder.select("完全无关内容", turns, now - 13 * 3600, now)
    assert expired and selected == []
    selected, _ = builder.select("继续上次话题", turns, now - 13 * 3600, now)
    assert len(selected) == settings.recent_turns
    model = replace(settings.models["ollama"], context_window_tokens=650, max_output_tokens=100)
    messages, kept = builder.fit(builder.groups(turns[-2:]), [{"role": "user", "content": "hi"}], [], model)
    assert messages[-1]["content"] == "hi" and len(kept) < 2
    relevant = [{"role": "user", "content": "important topic"}, {"role": "assistant", "content": "answer"}]
    irrelevant = [{"role": "user", "content": "other details"}, {"role": "assistant", "content": "more details"}]
    _, kept = builder.fit([relevant, irrelevant], [{"role": "user", "content": "important topic"}], [], model)
    assert relevant in kept
    try:
        builder.fit([], [{"role": "user", "content": "x" * 2000}], [], model)
    except ContextTooLong:
        pass
    else:
        raise AssertionError("oversized current message was accepted")
    clipped = ContextBuilder(replace(settings, max_tool_result_bytes=100)).clip_tool_result("中" * 100)
    assert "truncated" in clipped and len(clipped.encode()) <= 100
    print("context: ok")


if __name__ == "__main__":
    asyncio.run(check_context())
