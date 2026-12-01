from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from .loader import SkillLoader, SkillValidationError
from .schema import SkillContent, SkillDescriptor, SkillIssue


class SkillRegistry:
    def __init__(self, loader: SkillLoader | None = None) -> None:
        self.loader = loader or SkillLoader()
        self._skills: dict[str, SkillDescriptor] = {}
        self.issues: list[SkillIssue] = []

    def discover(self, roots: Iterable[Path]) -> None:
        skills: dict[str, SkillDescriptor] = {}
        issues: list[SkillIssue] = []
        for configured_root in roots:
            root = configured_root.expanduser().resolve()
            if not root.exists():
                continue
            if not root.is_dir():
                issues.append(SkillIssue(root, "Skill 根路径不是目录"))
                continue
            for child in sorted(root.iterdir(), key=lambda path: path.name):
                if child.name.startswith(".") or not child.is_dir():
                    continue
                skill_file = child / "SKILL.md"
                if not skill_file.exists():
                    continue
                try:
                    descriptor = self.loader.load_metadata(skill_file, root)
                except (OSError, UnicodeError, SkillValidationError) as exc:
                    issues.append(SkillIssue(skill_file, str(exc)))
                    continue
                name = descriptor.metadata.name
                if name in skills:
                    issues.append(
                        SkillIssue(skill_file, f"Skill 重名；已使用更高优先级的 {name}")
                    )
                    continue
                skills[name] = descriptor
        self._skills, self.issues = skills, issues

    def list(self) -> list[SkillDescriptor]:
        return list(self._skills.values())

    def get(self, name: str) -> SkillDescriptor:
        try:
            return self._skills[name]
        except KeyError as exc:
            raise KeyError(f"Skill 不存在: {name}") from exc

    def load(self, name: str) -> SkillContent:
        return self.loader.load_content(self.get(name))

