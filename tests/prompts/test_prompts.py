import asyncio
import tempfile
from pathlib import Path

from x_claw.prompts.renderer import PromptRenderer
from tests.config.loader import load_test_settings
from x_claw.agent.react import Agent
from x_claw.context.builder import ContextBuilder
from x_claw.tools.files import FileTools


async def check_prompts() -> None:
    renderer = PromptRenderer()
    assert "helpful assistant" in renderer.render("system")
    assert "Do not invent facts" in renderer.render("summary_system")
    assert "用户: 测试" in renderer.render("summary_user", history="用户: 测试")
    assert "旧结论" in renderer.render("history_summary", summary="旧结论", source_range="1-3")
    with tempfile.TemporaryDirectory() as directory:
        Path(directory, "example.txt").write_text("Value: ${value}", encoding="utf-8")
        custom = PromptRenderer(Path(directory))
        assert custom.render("example", value="{safe} $literal") == "Value: {safe} $literal"
        Path(directory, "system.txt").write_text("Custom system prompt", encoding="utf-8")
        settings = load_test_settings({})
        messages, _ = ContextBuilder(settings, custom).fit([], [{"role": "user", "content": "hi"}], [], settings.models["ollama"])
        assert messages[0]["content"] == "Custom system prompt"
        class FakeModels:
            async def chat(self, model, messages, tools):
                assert messages[0]["content"] == "Custom system prompt"
                return {"role": "assistant", "content": "ok"}
        result = await Agent(FakeModels(), FileTools(Path(directory) / "tools"), 1, 2, custom).run("ollama", [{"role": "user", "content": "hi"}])
        assert result["content"] == "ok"
        try:
            custom.render("example")
        except ValueError:
            pass
        else:
            raise AssertionError("missing prompt variable was accepted")
    print("prompts: ok")


if __name__ == "__main__":
    asyncio.run(check_prompts())
