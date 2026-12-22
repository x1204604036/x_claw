"""OpenAI-compatible text embeddings for long-term memory."""
import asyncio
import math

import httpx

from x_claw.config.settings import EmbeddingConfig


class EmbeddingClient:
    def __init__(self, config: EmbeddingConfig, client: httpx.AsyncClient | None = None):
        self.config = config
        self.client = client or httpx.AsyncClient()
        self._owns_client = client is None

    async def embed(self, text: str) -> list[float]:
        async with asyncio.timeout(self.config.timeout_seconds):
            response = await self.client.post(
                f"{self.config.base_url.rstrip('/')}/embeddings",
                headers={"Authorization": f"Bearer {self.config.api_key}"},
                json={"model": self.config.model, "input": text},
            )
            response.raise_for_status()
            data = response.json()
        try:
            vector = data["data"][0]["embedding"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError("Invalid embedding response") from exc
        if not isinstance(vector, list) or not vector or any(
            not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value)
            for value in vector
        ) or not any(vector):
            raise ValueError("Invalid embedding vector")
        return [float(value) for value in vector]

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()
