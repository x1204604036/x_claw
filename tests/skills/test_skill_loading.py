"""读取真实 Skill 目录并逐项打印模块功能。

运行：X_CLAW_SKILL_ROOT=./workspace/skills .venv/bin/python tests/skills/test_skill_loading.py
"""

import json
import os
from pathlib import Path

from x_claw.skills import SkillRegistry, SkillSelector


def print_result(title: str, data: object) -> None:
    print(f"\n=== {title} ===")
    print(json.dumps(data, ensure_ascii=False, indent=2))


def test_discover_and_list(root: Path) -> SkillRegistry:
    registry = SkillRegistry()
    registry.discover([root])
    print_result(
        "扫描和列出 Skill",
        {
            "root": str(root),
            "skills": [
                {
                    "name": item.metadata.name,
                    "description": item.metadata.description,
                    "version": item.metadata.version,
                    "required_tools": item.metadata.required_tools,
                    "keywords": item.metadata.keywords,
                    "path": str(item.path),
                }
                for item in registry.list()
            ],
            "issues": [
                {"path": str(issue.path), "message": issue.message}
                for issue in registry.issues
            ],
        },
    )
    return registry


def test_get_and_load(registry: SkillRegistry) -> None:
    details = []
    for descriptor in registry.list():
        name = descriptor.metadata.name
        found = registry.get(name)
        content = registry.load(name)
        details.append(
            {
                "name": found.metadata.name,
                "path": str(found.path),
                "instructions": content.instructions,
                "content_hash": content.content_hash,
            }
        )
    print_result("按名称查找并加载正文", details)


def test_select(registry: SkillRegistry) -> None:
    available_tools = {
        tool
        for descriptor in registry.list()
        for tool in descriptor.metadata.required_tools
    }
    selection = SkillSelector().select(registry, available_tools=available_tools)
    print_result(
        "筛选可用 Skill",
        {
            "available_tools": sorted(available_tools),
            "matches": [match.descriptor.metadata.name for match in selection.matches],
            "skipped": list(selection.skipped),
        },
    )


def test_select_with_restrictions(registry: SkillRegistry) -> None:
    target = registry.list()[0]
    name = target.metadata.name
    selector = SkillSelector()
    allowed = selector.select(
        registry,
        available_tools=set(target.metadata.required_tools),
        allowed_skills={name},
    )
    missing_tools = selector.select(
        registry, available_tools=set(), allowed_skills={name}
    )
    print_result(
        "白名单和缺失工具",
        {
            "allowed_matches": [match.descriptor.metadata.name for match in allowed.matches],
            "allowed_skipped": list(allowed.skipped),
            "missing_tools_matches": [
                match.descriptor.metadata.name for match in missing_tools.matches
            ],
            "missing_tools_skipped": list(missing_tools.skipped),
        },
    )


def test_duplicate_discovery(root: Path) -> None:
    registry = SkillRegistry()
    registry.discover([root, root])
    print_result(
        "重复目录的扫描问题",
        {
            "skill_names": [item.metadata.name for item in registry.list()],
            "issues": [
                {"path": str(issue.path), "message": issue.message}
                for issue in registry.issues
            ],
        },
    )


def main() -> None:
    configured_root = os.getenv("X_CLAW_SKILL_ROOT")
    if not configured_root:
        raise SystemExit("请设置 X_CLAW_SKILL_ROOT 为真实 Skill 目录")
    root = Path(configured_root).expanduser().resolve()
    if not root.is_dir():
        raise SystemExit(f"Skill 目录不存在: {root}")

    registry = test_discover_and_list(root)
    if not registry.list():
        raise SystemExit(f"未在 {root} 发现有效 Skill")
    test_get_and_load(registry)
    test_select(registry)
    test_select_with_restrictions(registry)
    test_duplicate_discovery(root)


if __name__ == "__main__":
    main()
