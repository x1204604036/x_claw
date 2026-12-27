"""Model-based long-term memory extraction and response validation."""
import asyncio

from tests.config.loader import load_test_settings
from x_claw.context.builder import ContextBuilder
from x_claw.memory.extractor import MemoryExtractor
from x_claw.prompts.renderer import PromptRenderer


async def check_extractor() -> None:
    settings = load_test_settings({})
    class Models:
        def __init__(self, result):
            self.result = result
            self.messages = None
        async def chat(self, model, messages, tools=None, **options):
            assert model == "ollama" and tools is None
            assert options == {"response_format": {"type": "json_object"}, "reasoning_effort": "none"}
            self.messages = messages
            return {"role": "assistant", "content": self.result}

    user_text = "我的报告请继续用中文写"
    models = Models('{"memories":[{"category":"preference","key":"报告语言","content":"报告使用中文","evidence":"报告请继续用中文写"}]}')
    extractor = MemoryExtractor(models, ContextBuilder(settings), PromptRenderer(), 2)
    found = await extractor.extract("ollama", settings.models["ollama"], user_text, [])
    assert len(found) == 1 and found[0]["content"] == "报告使用中文"
    assert found[0]["evidence"] == "报告请继续用中文写"
    assert user_text in models.messages[1]["content"]
    assert "JSON" in models.messages[0]["content"]
    models.result = '{"memories":[{"category":"goal","key":"学习目标","content":"长期学习Rust","evidence":"长期学习 Rust"}]}'
    found = await extractor.extract('ollama', settings.models['ollama'], '长期学习Rust', [])
    assert len(found) == 1 and found[0]['evidence'] == '长期学习Rust', found
    assert await extractor.extract('ollama', settings.models['ollama'], '长期学习Go', []) == []
    diagnostics = {}
    assert await extractor.extract("ollama", settings.models["ollama"], "下周的报告请继续用中文写", [], diagnostics=diagnostics) == []
    assert diagnostics["skip_reason"] == "temporary_scope"
    previous = {"id": "known-id", "version": 3, "category": "preference", "memory_key": "报告语言", "content": "报告使用英文"}
    models.result = '{"memories":[{"category":"fact","key":"新键","content":"报告使用中文","evidence":"报告请继续用中文写","target_memory_id":"known-id","scope":"project"}]}'
    updated = await extractor.extract("ollama", settings.models["ollama"], user_text, [previous])
    assert updated[0]["key"] == "报告语言" and updated[0]["category"] == "preference"
    assert updated[0]["expected_version"] == 3
    models.result = models.result.replace("known-id", "foreign-id")
    assert await extractor.extract("ollama", settings.models["ollama"], user_text, [previous]) == []

    models.result = '{"memories":[{"category":"fact","key":"职业","content":"用户是医生","evidence":"我是医生"}]}'
    assert await extractor.extract("ollama", settings.models["ollama"], user_text, []) == []
    models.result = '{"memories":[]}'
    assert await extractor.extract("ollama", settings.models["ollama"], "今天星期几？", []) == []
    models.result = '{"memories":[{"category":"preference","key":"报告语言","content":"报告使用中文","evidence":"报告请继续用中文写","scope":[]}]}'
    assert await extractor.extract("ollama", settings.models["ollama"], user_text, []) == []
    models.result = "not json"
    try:
        await extractor.extract("ollama", settings.models["ollama"], user_text, [])
    except ValueError:
        pass
    else:
        raise AssertionError("malformed model JSON was accepted")
    class SlowModels:
        async def chat(self, model, messages, tools=None, **options):
            await asyncio.sleep(0.05)
            return {"role": "assistant", "content": '{"memories":[]}'}
    slow = MemoryExtractor(SlowModels(), ContextBuilder(settings), PromptRenderer(), 0.001)
    try:
        await slow.extract("ollama", settings.models["ollama"], user_text, [])
    except TimeoutError:
        pass
    else:
        raise AssertionError("memory extraction timeout was ignored")
    print("memory extractor: ok")


if __name__ == "__main__":
    asyncio.run(check_extractor())
