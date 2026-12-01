from __future__ import annotations

from dataclasses import dataclass
import re

from .registry import SkillRegistry
from .schema import SkillDescriptor


@dataclass(frozen=True, slots=True)
class SkillMatch:
    descriptor: SkillDescriptor


@dataclass(frozen=True, slots=True)
class SkillSelection:
    matches: tuple[SkillMatch, ...]
    skipped: tuple[dict[str, object], ...]


class SkillSelector:
    def select(
        self,
        registry: SkillRegistry,
        *,
        available_tools: set[str],
        allowed_skills: set[str] | None = None,
        query: str | None = None,
        limit: int = 3,
    ) -> SkillSelection:
        matches: list[SkillMatch] = []
        skipped: list[dict[str, object]] = []
        for descriptor in registry.list():
            metadata = descriptor.metadata
            if allowed_skills is not None and metadata.name not in allowed_skills:
                skipped.append({"name": metadata.name, "reason": "not_allowed"})
                continue
            missing_tools = sorted(set(metadata.required_tools) - available_tools)
            if missing_tools:
                skipped.append(
                    {
                        "name": metadata.name,
                        "reason": "missing_tools",
                        "missing_tools": missing_tools,
                    }
                )
                continue
            if query is not None:
                score = _relevance(query, metadata.name, metadata.description, metadata.keywords)
                if score < 0.12:
                    skipped.append({"name": metadata.name, "reason": "low_relevance", "score": round(score, 4)})
                    continue
            else:
                score = 1.0
            matches.append((score, SkillMatch(descriptor)))
        matches.sort(key=lambda item: item[0], reverse=True)
        return SkillSelection(tuple(item for _, item in matches[:limit]), tuple(skipped))


def _relevance(query: str, name: str, description: str, keywords: tuple[str, ...]) -> float:
    lowered = query.lower()
    searchable = " ".join((name, description, *keywords)).lower()
    query_terms = set(re.findall(r"[a-z0-9_+#.-]+", lowered))
    skill_terms = set(re.findall(r"[a-z0-9_+#.-]+", searchable))
    query_cn = "".join(re.findall(r"[\u4e00-\u9fff]", lowered))
    skill_cn = "".join(re.findall(r"[\u4e00-\u9fff]", searchable))
    query_terms.update(query_cn)
    query_terms.update(query_cn[i:i + 2] for i in range(max(0, len(query_cn) - 1)))
    skill_terms.update(skill_cn)
    skill_terms.update(skill_cn[i:i + 2] for i in range(max(0, len(skill_cn) - 1)))
    overlap = len(query_terms & skill_terms) / max(1, len(query_terms))
    hits = sum(1 for keyword in keywords if keyword.lower() in lowered)
    name_hit = 1.0 if name.replace("-", " ") in lowered else 0.0
    return overlap * 0.6 + min(1.0, hits / 2) * 0.3 + name_hit * 0.1
