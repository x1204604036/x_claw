from __future__ import annotations

from ..config import AppConfig
from ..core.protocols import LLMProvider
from .ollama import OllamaProvider
from .openai_compatible import OpenAICompatibleProvider
from .qwen import QwenProvider


def create_provider(config: AppConfig, name: str | None = None) -> LLMProvider:
    provider_name = (name or config.default_provider).lower()
    if provider_name == "qwen":
        return QwenProvider(config.providers["qwen"])
    if provider_name in {"openai", "openai-compatible", "remote"}:
        return OpenAICompatibleProvider(config.providers["openai"])
    if provider_name == "ollama":
        return OllamaProvider(config.providers["ollama"])
    raise ValueError(f"Provider {provider_name!r} 不能由生产工厂创建")

