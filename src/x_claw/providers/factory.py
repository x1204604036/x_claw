from __future__ import annotations

from dataclasses import replace

from ..config import AppConfig
from ..core.protocols import LLMProvider
from .ollama import OllamaProvider
from .openai_compatible import OpenAICompatibleProvider
from .qwen import QwenProvider


def create_provider(
    config: AppConfig,
    name: str | None = None,
    *,
    model: str | None = None,
) -> LLMProvider:
    provider_name = (name or config.default_provider).lower()
    if provider_name == "qwen":
        provider_config = config.providers["qwen"]
        return QwenProvider(replace(provider_config, model=model) if model else provider_config)
    if provider_name in {"openai", "openai-compatible", "remote"}:
        provider_config = config.providers["openai"]
        return OpenAICompatibleProvider(
            replace(provider_config, model=model) if model else provider_config
        )
    if provider_name == "ollama":
        provider_config = config.providers["ollama"]
        return OllamaProvider(replace(provider_config, model=model) if model else provider_config)
    raise ValueError(f"Provider {provider_name!r} 不能由生产工厂创建")
