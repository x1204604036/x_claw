"""A remembered preference must survive a new session and be correctable."""
import asyncio
import json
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
            async def chat(self, name, messages, tools=None, **options):
                if tools:
                    self.inputs.append(messages)
                    return {"role": "assistant", "content": "好的"}
                source = messages[1]["content"]
                cases = {
                    "记住我喜欢红色": ('preference', '喜欢的颜色', '我喜欢红色'),
                    "记住我喜欢蓝色": ('preference', '喜欢的颜色', '我喜欢蓝色'),
                    "我喜欢咖啡": ('preference', '喜欢的饮品', '我喜欢咖啡'),
                    "我的名字是小明": ('fact', '我的名字', '我的名字是小明'),
                    "我的报告一直使用中文写": ('preference', '报告语言', '报告使用中文'),
                }
                for utterance, (category, key, content) in cases.items():
                    if f"本轮用户消息：\n{utterance}\n" in source:
                        payload = {"memories": [{"category": category, "key": key, "content": content, "evidence": utterance}]}
                        return {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)}
                if "本轮用户消息：\n让模型提取失败\n" in source:
                    return {"role": "assistant", "content": "invalid json"}
                return {"role": "assistant", "content": '{"memories":[]}'}
        models = Models()
        context = ContextBuilder(settings)
        service = SessionService(store, context, Agent(models, FileTools(root / "tools"), 2, 10), models, settings, memories=memories)
        async def chat(*args):
            result = await service.chat(*args)
            # Deterministic queue drain: production consumes these jobs in its lifecycle worker.
            while await service.memory_worker.process_once():
                pass
            return result
        first = (await service.create())["session_id"]
        key = str(uuid.uuid4())
        await chat(first, key, "ollama", "记住我喜欢红色")
        await chat(first, key, "ollama", "记住我喜欢红色")
        assert len(await memories.list("local")) == 1
        await service.delete(first)
        second = (await service.create())["session_id"]
        await chat(second, str(uuid.uuid4()), "ollama", "我喜欢什么颜色？")
        assert "我喜欢红色" in str(models.inputs[-1])
        await chat(second, str(uuid.uuid4()), "ollama", "记住我喜欢蓝色")
        third = (await service.create())["session_id"]
        await chat(third, str(uuid.uuid4()), "ollama", "我喜欢什么颜色？")
        assert "我喜欢蓝色" in str(models.inputs[-1])
        assert "我喜欢红色" not in str(models.inputs[-1])
        await chat(third, str(uuid.uuid4()), "ollama", "我喜欢咖啡")
        assert len([item for item in await memories.list("local") if item["category"] == "preference"]) == 2
        await chat(third, str(uuid.uuid4()), "ollama", "我喜欢什么颜色？")
        assert "我喜欢蓝色" in str(models.inputs[-1])
        await chat(third, str(uuid.uuid4()), "ollama", "我的名字是小明")
        fourth = (await service.create())["session_id"]
        await chat(fourth, str(uuid.uuid4()), "ollama", "我的名字是什么？")
        assert "我的名字是小明" in str(models.inputs[-1])
        await chat(fourth, str(uuid.uuid4()), "ollama", "下周的报告请继续用中文写")
        assert len(await memories.list("local")) == 3
        await chat(fourth, str(uuid.uuid4()), "ollama", "我的报告一直使用中文写")
        fifth = (await service.create())["session_id"]
        await chat(fifth, str(uuid.uuid4()), "ollama", "报告语言是什么？")
        assert "报告使用中文" in str(models.inputs[-1])
        result = await chat(fifth, str(uuid.uuid4()), "ollama", "让模型提取失败")
        assert result["content"] == "好的"
        assert len(await memories.list("local")) == 4
    print("long-term integration: ok")


if __name__ == "__main__":
    asyncio.run(check_long_term_integration())
