from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ExtractedMemory:
    kind: str
    content: str
    importance: float


class RuleBasedMemoryExtractor:
    """第一版候选提取器：只处理明确的用户自述，不猜测隐含事实。"""

    _sensitive_markers = (
        "密码",
        "密钥",
        "api key",
        "apikey",
        "access token",
        "身份证",
        "银行卡",
    )
    _patterns = (
        (
            "identity",
            re.compile(r"(?:我叫|我的名字是)\s*([^，。！？,.!?\s]{1,20})"),
            lambda value: f"用户姓名是 {value}",
            0.90,
        ),
        (
            "preference",
            re.compile(r"我(?:更|比较|最)?(?:喜欢|偏好|习惯于?)\s*([^。！？!?]{1,120})"),
            lambda value: f"用户偏好 {value.strip('，, ')}",
            0.80,
        ),
        (
            "preference",
            re.compile(r"我通常(?:使用|用)\s*([^。！？!?]{1,120})"),
            lambda value: f"用户通常使用 {value.strip('，, ')}",
            0.72,
        ),
    )

    def extract(self, user_text: str) -> list[ExtractedMemory]:
        lowered = user_text.lower()
        if any(marker in lowered for marker in self._sensitive_markers):
            return []
        results: list[ExtractedMemory] = []
        seen: set[str] = set()
        for kind, pattern, formatter, importance in self._patterns:
            for match in pattern.finditer(user_text):
                content = formatter(match.group(1).strip())
                normalized = re.sub(r"\s+", "", content.lower())
                if normalized in seen:
                    continue
                seen.add(normalized)
                results.append(ExtractedMemory(kind, content, importance))
        return results

