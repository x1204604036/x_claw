from __future__ import annotations

from dataclasses import replace

from ..config import AppConfig
from ..core.protocols import LLMProvider
from .fake import FakeProvider
from .ollama import OllamaProvider
from .openai_compatible import OpenAICompatibleProvider
from .qwen import QwenProvider
from .retry import RetryingProvider


def create_provider(
    config: AppConfig,
    name: str | None = None,
    *,
    model: str | None = None,
) -> LLMProvider:
    provider_name = (name or config.default_provider).lower()
    if provider_name == "fake":
        provider = FakeProvider(())
        provider.model = config.resolve_model("fake", model)
        return provider
    if provider_name == "qwen":
        provider_config = config.providers["qwen"]
        selected_model = config.resolve_model(provider_name, model)
        return _with_retry(
            QwenProvider(replace(provider_config, model=selected_model)),
            provider_config,
        )
    if provider_name in {"openai", "openai-compatible", "remote"}:
        provider_name = "openai"
        provider_config = config.providers["openai"]
        selected_model = config.resolve_model(provider_name, model)
        return _with_retry(
            OpenAICompatibleProvider(replace(provider_config, model=selected_model)),
            provider_config,
        )
    if provider_name == "ollama":
        provider_config = config.providers["ollama"]
        selected_model = config.resolve_model(provider_name, model)
        return _with_retry(
            OllamaProvider(replace(provider_config, model=selected_model)),
            provider_config,
        )
    raise ValueError(f"Provider {provider_name!r} 不能由生产工厂创建")


def _with_retry(provider: LLMProvider, config) -> LLMProvider:
    return RetryingProvider(
        provider,
        max_retries=config.max_retries,
        base_delay_seconds=config.retry_base_seconds,
        max_delay_seconds=config.retry_max_seconds,
    )
