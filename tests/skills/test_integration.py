"""Skills must survive sessions, respect budgets and record real tool evidence."""
import asyncio
import json
import tempfile
from dataclasses import replace
from pathlib import Path

from tests.config.loader import load_test_settings
from tests.skills.fixtures import listing_skill
from x_claw.agent.react import Agent
from x_claw.context.builder import ContextBuilder
from x_claw.memory.service import SessionService
from x_claw.memory.store import SessionStore
from x_claw.tools.files import FileTools


async def check_skill_integration():
    from x_claw.skills.store import SkillStore
    from x_claw.skills.retriever import SkillRetriever
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = load_test_settings({})
        sessions = SessionStore(root / "sessions.db")
        await sessions.initialize()
        skills = SkillStore(sessions)
        tools = FileTools(root / "tools")
        (root / "tools" / "example.txt").write_text("hello")
        definition = listing_skill()
        item = await skills.save(definition, status="active")
        retriever = SkillRetriever(skills, tools)
        assert (await retriever.search("列出文件"))[0]["id"] == item["id"]
        assert await retriever.search("如何烘焙巧克力蛋糕") == []
        assert await retriever.search("列出文件", limit=0) == []
        # Missing dependencies must exclude a previously enabled skill.
        bad = {**listing_skill(), "name": "missing", "required_tools": ["unavailable"]}
        await skills.save(bad, status="active")
        assert all(row["name"] != "missing" for row in await retriever.search("列出文件"))

        class Models:
            async def chat(self, model, messages, schemas):
                system = messages[0]["content"]
                assert "list_directory" in system, "skill lost between ReAct rounds"
                if messages[-1]["role"] == "user":
                    return {"tool_calls": [{"id": "list", "function": {"name": "list_files", "arguments": '{"path":"."}'}}]}
                assert "example.txt" in messages[-1]["content"]
                return {"content": "example.txt"}
        models = Models()
        agent = Agent(models, tools, 3, 5)
        service = SessionService(sessions, ContextBuilder(settings), agent, models, settings, skills=skills, skill_retriever=retriever)
        session = (await service.create())["session_id"]
        response = await service.chat(session, "one", "ollama", "列出文件")
        assert response["content"] == "example.txt"
        assert response["recalled_skills"] == [{"id": item["id"], "name": "list_directory", "version": 1}]
        call = response["tool_calls"][0]
        assert call["arguments"] == {"path": "."} and call["status"] == "succeeded"
        evidence = await skills.experiences()
        assert len(evidence) == 1 and evidence[0]["calls"][0]["arguments"] == {"path": "."}
        assert (await service.chat(session, "one", "ollama", "列出文件")) == response
        assert len(await skills.experiences()) == 1
        next_session = (await service.create())["session_id"]
        await service.chat(next_session, "two", "ollama", "查看目录有什么")
        assert len(await skills.experiences()) == 2
        # Budget exclusion is explicit; a large skill must not evict the current request.
        context = ContextBuilder(settings)
        huge = {**item, "definition": {**definition, "instructions": ["很长的操作" * 10000]}}
        diagnostics = {}
        messages, _ = context.fit([], [{"role": "user", "content": "列出文件"}], tools.schemas, settings.models["ollama"], skills=[huge], skill_diagnostics=diagnostics)
        assert "list_directory" not in messages[0]["content"]
        assert diagnostics["excluded"][0]["reason"] == "skill_budget"
        await skills.delete(item["id"])
        assert await retriever.search("列出文件") == []
        await service.delete(session)
        assert len(await skills.experiences()) == 1, "manual session deletion retained raw learning evidence"
    print("skills/integration: ok")


if __name__ == "__main__":
    asyncio.run(check_skill_integration())
