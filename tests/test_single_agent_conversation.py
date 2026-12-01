import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from x_claw.agents.registry import AgentRegistry
from x_claw.agents.spec import AgentSpec
from x_claw.application.conversation import ChatCommand, ConversationService
from x_claw.application.inbox import AgentInbox
from x_claw.application.request_tasks import RequestTaskService
from x_claw.config import AppConfig
from x_claw.tools.factory import build_tool_registry


class SingleAgentConversationTest(unittest.IsolatedAsyncioTestCase):
    async def test_chat_discovers_skill_added_after_service_creation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            agent = AgentSpec(
                name="assistant", description="通用助手", provider="fake", tools=("calculator",),
                skills=("new-guide",),
            )
            config = AppConfig(
                workspace=root,
                skill_directories=(root / "skills",),
                agents={"assistant": agent},
            )
            provider = SimpleNamespace(name="fake", model="fake-model")
            models = SimpleNamespace(
                select=lambda *args, **kwargs: SimpleNamespace(provider="fake", model="fake-model"),
                get=lambda *args, **kwargs: provider,
                fallback_chain=lambda *args: (),
            )
            executor = SimpleNamespace(execute=AsyncMock(return_value="answer"))
            service = ConversationService(
                config, AgentRegistry(config.agents.values()), models,
                AgentInbox(RequestTaskService()), executor,
                tools=build_tool_registry(),
            )
            skill_dir = root / "skills" / "new-guide"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(
                "---\nname: new-guide\ndescription: 新增指引\nversion: 1.0.0\n"
                "required_tools: [calculator]\n---\n\n使用计算器。\n",
                encoding="utf-8",
            )

            await service.chat(ChatCommand("你好", session_id="session"), (), "request")

            request = executor.execute.await_args.args[0]
            self.assertEqual(request.selected_skills, ("new-guide",))

    async def test_chat_uses_only_configured_default_agent(self) -> None:
        config = AppConfig()
        provider = SimpleNamespace(name="fake", model="fake-model")
        models = SimpleNamespace(
            select=lambda *args, **kwargs: SimpleNamespace(provider="fake", model="fake-model"),
            get=lambda *args, **kwargs: provider,
            fallback_chain=lambda *args: (),
        )
        executor = SimpleNamespace(execute=AsyncMock(return_value="answer"))
        service = ConversationService(
            config,
            AgentRegistry(config.agents.values()),
            models,
            AgentInbox(RequestTaskService()),
            executor,
            tools=build_tool_registry(),
        )

        result = await service.chat(ChatCommand("你好", session_id="session"), (), "request")

        self.assertEqual(result, "answer")
        request = executor.execute.await_args.args[0]
        self.assertEqual(request.agent_spec.name, "assistant")
        self.assertIsNone(request.routing)


if __name__ == "__main__":
    unittest.main()
