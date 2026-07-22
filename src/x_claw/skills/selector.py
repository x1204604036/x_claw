from __future__ import annotations

import re
from dataclasses import dataclass

from .registry import SkillRegistry
from .schema import SkillDescriptor


@dataclass(frozen=True, slots=True)
class SkillMatch:
    descriptor: SkillDescriptor
    score: float


@dataclass(frozen=True, slots=True)
class SkillSelection:
    matches: tuple[SkillMatch, ...]
    skipped: tuple[dict[str, object], ...]


class SkillSelector:
    def select(
        self,
        query: str,
        registry: SkillRegistry,
        *,
        available_tools: set[str],
        allowed_skills: set[str] | None = None,
        limit: int = 3,
    ) -> SkillSelection:
        query_terms = _terms(query)
        matches: list[SkillMatch] = []
        skipped: list[dict[str, object]] = []
        lowered_query = query.lower()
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
            searchable = " ".join(
                [metadata.name, metadata.description, *metadata.keywords]
            ).lower()
            skill_terms = _terms(searchable)
            overlap = len(query_terms & skill_terms) / max(1, len(query_terms))
            keyword_hits = sum(
                1 for keyword in metadata.keywords if keyword.lower() in lowered_query
            )
            name_hit = 1.0 if metadata.name.replace("-", " ") in lowered_query else 0.0
            score = overlap * 0.6 + min(1.0, keyword_hits / 2) * 0.3 + name_hit * 0.1
            if score < 0.12:
                skipped.append(
                    {"name": metadata.name, "reason": "low_score", "score": round(score, 4)}
                )
                continue
            matches.append(SkillMatch(descriptor, round(score, 4)))
        matches.sort(key=lambda item: item.score, reverse=True)
        return SkillSelection(tuple(matches[:limit]), tuple(skipped))


def _terms(text: str) -> set[str]:
    lowered = text.lower()
    terms = set(re.findall(r"[a-z0-9_+#.-]+", lowered))
    chinese = "".join(re.findall(r"[\u4e00-\u9fff]", lowered))
    terms.update(chinese)
    terms.update(chinese[index : index + 2] for index in range(max(0, len(chinese) - 1)))
    return {term for term in terms if term}
