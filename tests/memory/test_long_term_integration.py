"""A remembered preference must survive a new session and be correctable."""
import asyncio
import tempfile
import uuid
from pathlib import Path

from tests.config.loader import load_test_settings
from x_claw.agent.react import Agent
from x_claw.context.builder import ContextBuilder
from x_claw.memory.long_term import LongTermMemoryStore
from x_claw.memory.service import SessionService
from x_claw.memory.store import SessionStore
from x_claw.tools.files import FileTools


async def check_long_term_integration() -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = load_test_settings({})
        store = SessionStore(root / "sessions.db")
        memories = LongTermMemoryStore(root / "sessions.db")
        await store.initialize()
        await memories.initialize()
        class Models:
            def __init__(self):
                self.inputs = []
            async def chat(self, name, messages, tools=None):
                self.inputs.append(messages)
                return {"role": "assistant", "content": "好的"}
        models = Models()
        context = ContextBuilder(settings)
        service = SessionService(store, context, Agent(models, FileTools(root / "tools"), 2, 10), models, settings, memories=memories)
        first = (await service.create())["session_id"]
        key = str(uuid.uuid4())
        await service.chat(first, key, "ollama", "记住我喜欢红色")
        await service.chat(first, key, "ollama", "记住我喜欢红色")
        assert len(await memories.list("local")) == 1
        await service.delete(first)
        second = (await service.create())["session_id"]
        await service.chat(second, str(uuid.uuid4()), "ollama", "我喜欢什么颜色？")
        assert "我喜欢红色" in str(models.inputs[-1])
        await service.chat(second, str(uuid.uuid4()), "ollama", "记住我喜欢蓝色")
        third = (await service.create())["session_id"]
        await service.chat(third, str(uuid.uuid4()), "ollama", "我喜欢什么颜色？")
        assert "我喜欢蓝色" in str(models.inputs[-1])
        assert "我喜欢红色" not in str(models.inputs[-1])
        await service.chat(third, str(uuid.uuid4()), "ollama", "我喜欢咖啡")
        assert len([item for item in await memories.list("local") if item["category"] == "preference"]) == 2
        await service.chat(third, str(uuid.uuid4()), "ollama", "我喜欢什么颜色？")
        assert "我喜欢蓝色" in str(models.inputs[-1])
        await service.chat(third, str(uuid.uuid4()), "ollama", "我的名字是小明")
        fourth = (await service.create())["session_id"]
        await service.chat(fourth, str(uuid.uuid4()), "ollama", "我的名字是什么？")
        assert "我的名字是小明" in str(models.inputs[-1])
    print("long-term integration: ok")


if __name__ == "__main__":
    asyncio.run(check_long_term_integration())
