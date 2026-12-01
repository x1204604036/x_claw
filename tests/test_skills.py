import tempfile
import unittest
from pathlib import Path

from x_claw.cli import _execute_turn
from x_claw.config import AppConfig
from x_claw.core.models import Message, ModelResponse
from x_claw.providers.fake import FakeProvider
from x_claw.skills import SkillRegistry, SkillSelector
from x_claw.application.context import select_skills
from x_claw.storage import Database, RunStore, SessionStore
from x_claw.tools.factory import build_tool_registry


VALID_SKILL = """---
name: calculator-guide
description: 使用 calculator 工具完成算术计算
version: 0.1.0
required_tools:
  - calculator
keywords: [计算, 算术, calculator]
---

# Calculator Guide

必须调用 calculator 工具，不要编造结果。
"""


class SkillRegistryTest(unittest.TestCase):
    def test_next_turn_discovers_new_skill_in_existing_registry(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first = root / "calculator-guide"
            first.mkdir()
            (first / "SKILL.md").write_text(VALID_SKILL, encoding="utf-8")
            registry = SkillRegistry()
            registry.discover([root])

            added = root / "new-guide"
            added.mkdir()
            (added / "SKILL.md").write_text(
                "---\nname: new-guide\ndescription: 新增指引\nversion: 1.0.0\n"
                "required_tools: [calculator]\n---\n\n新的操作说明。\n",
                encoding="utf-8",
            )
            class Recorder:
                def emit(self, *args, **kwargs) -> None:
                    pass

            loaded = select_skills(
                AppConfig(workspace=root, skill_directories=(root,)),
                build_tool_registry(),
                Recorder(),
                registry=registry,
            )

            self.assertIn("new-guide", [item.descriptor.metadata.name for item in loaded])
            self.assertEqual(registry.get("new-guide").metadata.version, "1.0.0")

    def test_discovers_metadata_and_loads_body_on_demand(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            skill_dir = root / "calculator-guide"
            skill_dir.mkdir()
            (skill_dir / "SKILL.md").write_text(VALID_SKILL, encoding="utf-8")

            registry = SkillRegistry()
            registry.discover([root])

            self.assertEqual(len(registry.list()), 1)
            descriptor = registry.get("calculator-guide")
            self.assertEqual(descriptor.metadata.required_tools, ("calculator",))
            content = registry.load("calculator-guide")
            self.assertIn("必须调用 calculator", content.instructions)
            self.assertEqual(len(content.content_hash), 64)

    def test_invalid_directory_name_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            skill_dir = root / "wrong-directory"
            skill_dir.mkdir()
            (skill_dir / "SKILL.md").write_text(VALID_SKILL, encoding="utf-8")

            registry = SkillRegistry()
            registry.discover([root])

            self.assertEqual(registry.list(), [])
            self.assertIn("目录名", registry.issues[0].message)

    def test_symlink_cannot_escape_skill_root(self) -> None:
        with tempfile.TemporaryDirectory() as root_dir, tempfile.TemporaryDirectory() as outside_dir:
            root = Path(root_dir)
            outside = Path(outside_dir) / "escaped"
            outside.mkdir()
            (outside / "SKILL.md").write_text(
                VALID_SKILL.replace("calculator-guide", "escaped", 1),
                encoding="utf-8",
            )
            (root / "escaped").symlink_to(outside, target_is_directory=True)

            registry = SkillRegistry()
            registry.discover([root])

            self.assertEqual(registry.list(), [])
            self.assertIn("越过", registry.issues[0].message)

    def test_selector_skips_skill_when_required_tool_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            skill_dir = root / "calculator-guide"
            skill_dir.mkdir()
            (skill_dir / "SKILL.md").write_text(VALID_SKILL, encoding="utf-8")
            registry = SkillRegistry()
            registry.discover([root])

            selection = SkillSelector().select(
                registry,
                available_tools=set(),
            )

            self.assertEqual(selection.matches, ())
            self.assertEqual(selection.skipped[0]["reason"], "missing_tools")

    def test_web_research_skill_is_available_with_required_tools(self) -> None:
        root = Path(__file__).resolve().parents[1] / "workspace" / "skills"
        registry = SkillRegistry()
        registry.discover([root])

        selection = SkillSelector().select(
            registry,
            available_tools={"web_search", "web_fetch"},
        )

        names = [item.descriptor.metadata.name for item in selection.matches]
        self.assertIn("web-research", names)
        content = registry.load("web-research")
        self.assertIn("web_search", content.instructions)
        self.assertIn("来源", content.instructions)

    def test_selector_returns_all_eligible_skills_without_scoring(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            skill_dir = root / "calculator-guide"
            skill_dir.mkdir()
            (skill_dir / "SKILL.md").write_text(VALID_SKILL, encoding="utf-8")
            other = root / "plain-guide"
            other.mkdir()
            (other / "SKILL.md").write_text(
                "---\nname: plain-guide\ndescription: 通用指引\nversion: 1.0.0\n---\n\n通用正文。\n",
                encoding="utf-8",
            )
            registry = SkillRegistry()
            registry.discover([root])

            selection = SkillSelector().select(
                registry,
                available_tools={"calculator"},
                allowed_skills={"calculator-guide", "plain-guide"},
            )

            self.assertEqual(
                [item.descriptor.metadata.name for item in selection.matches],
                ["calculator-guide", "plain-guide"],
            )
            self.assertFalse(hasattr(selection.matches[0], "score"))


class SkillRuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def test_matching_skill_is_injected_and_traced(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            skill_root = root / "skills"
            skill_dir = skill_root / "calculator-guide"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(VALID_SKILL, encoding="utf-8")
            config = AppConfig(workspace=root, skill_directories=(skill_root,))
            database = Database(root / "x_claw.db")
            database.initialize()
            sessions = SessionStore(database)
            runs = RunStore(database)
            session_id = sessions.ensure("skill-demo")
            provider = FakeProvider(
                [ModelResponse(Message(role="assistant", content="结果是 4"))]
            )

            result = await _execute_turn(
                config,
                sessions,
                runs,
                provider,
                session_id,
                "请帮我计算 2+2",
            )

            system_prompt = provider.requests[0][0].content or ""
            self.assertIn("<selected_skills>", system_prompt)
            self.assertIn('name="calculator-guide"', system_prompt)
            event_types = [event["event_type"] for event in runs.events(result.run_id)]
            self.assertIn("skill.discovery.completed", event_types)
            self.assertIn("skill.selection.completed", event_types)
            self.assertIn("skill.loaded", event_types)
            self.assertIn("skill.injected", event_types)


if __name__ == "__main__":
    unittest.main()
