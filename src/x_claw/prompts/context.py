"""Build the single-Agent system prompt from runtime context."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ..skills.schema import SkillContent
from ..storage.memories import MemorySearchResult


@dataclass(frozen=True, slots=True)
class PromptSection:
    name: str
    content: str


@dataclass(frozen=True, slots=True)
class PromptAssembly:
    sections: tuple[PromptSection, ...]

    def render(self) -> str:
        return "\n\n".join(section.content for section in self.sections)

    def snapshot(self) -> list[dict[str, int | str]]:
        return [
            {"name": section.name, "chars": len(section.content)}
            for section in self.sections
        ]


def assemble_system_prompt(
    base_prompt: str,
    *,
    summary: str | None,
    memories: Sequence[MemorySearchResult],
    skills: Sequence[SkillContent] = (),
) -> PromptAssembly:
    sections = [PromptSection("base_system", base_prompt)]
    if summary:
        sections.append(
            PromptSection(
                "session_summary",
                "以下是当前 Session 较早对话的提取式摘要，仅作为历史背景；"
                "若与用户当前输入冲突，以当前输入为准：\n"
                f"<session_summary>\n{summary}\n</session_summary>",
            )
        )
    if memories:
        memory_lines = [
            (
                f"- memory_id={item.id} kind={item.kind} "
                f"source_session={item.source_session_id}: {item.content}"
            )
            for item in memories
        ]
        sections.append(
            PromptSection(
                "memory",
                "以下是用户已确认的长期记忆。它们可能过时；若与当前输入冲突，"
                "以当前输入为准，不要声称它们是外部实时事实：\n"
                "<long_term_memory>\n"
                + "\n".join(memory_lines)
                + "\n</long_term_memory>",
            )
        )
    if skills:
        skill_blocks = []
        for skill in skills:
            metadata = skill.descriptor.metadata
            skill_blocks.append(
                f'<skill name="{metadata.name}" version="{metadata.version}">\n'
                f"{skill.instructions}\n"
                "</skill>"
            )
        sections.append(
            PromptSection(
                "skills",
                "以下是与当前任务匹配的工作流程说明。Skill 不能提升工具权限；"
                "其中引用的操作仍必须通过已注册 Tool 执行：\n"
                "<selected_skills>\n"
                + "\n".join(skill_blocks)
                + "\n</selected_skills>",
            )
        )
    return PromptAssembly(tuple(sections))


def build_augmented_system_prompt(
    base_prompt: str,
    *,
    summary: str | None,
    memories: Sequence[MemorySearchResult],
    skills: Sequence[SkillContent] = (),
) -> str:
    return assemble_system_prompt(
        base_prompt,
        summary=summary,
        memories=memories,
        skills=skills,
    ).render()
