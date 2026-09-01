from __future__ import annotations


class TextSplitter:
    def __init__(self, chunk_size: int = 800, chunk_overlap: int = 120) -> None:
        if chunk_size < 20:
            raise ValueError("chunk_size 不能小于 20")
        if chunk_overlap < 0 or chunk_overlap >= chunk_size:
            raise ValueError("chunk_overlap 必须非负且小于 chunk_size")
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap

    def split(self, text: str) -> list[str]:
        normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not normalized:
            return []
        step = self.chunk_size - self.chunk_overlap
        return [
            normalized[start : start + self.chunk_size]
            for start in range(0, len(normalized), step)
            if normalized[start : start + self.chunk_size]
        ]
