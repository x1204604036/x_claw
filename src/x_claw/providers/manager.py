"""Provider creation, caching and per-conversation fallback selection."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from ..config import AppConfig
from .concurrency import ConcurrencyLimitedProvider
from .factory import create_provider
from .retry import RetryingProvider


@dataclass(frozen=True, slots=True)
class ModelSelection:
    provider: str
    model: str
    source: str


@dataclass(frozen=True, slots=True)
class ModelTransition:
    from_provider: str
    from_model: str
    to_provider: str
    to_model: str
    reason: str
    attempt: int


class ProviderManager:
    def __init__(self, config: AppConfig, provider_factory=create_provider) -> None:
        self.config = config
        self._factory = provider_factory
        self._gates: dict[str, asyncio.Semaphore] = {}
        self._providers: dict[tuple[str, str], object] = {}

    def get(self, name: str | None = None, *, model: str | None = None):
        provider_name = self._canonical_name(name or self.config.default_provider)
        selected_model = self.config.resolve_model(provider_name, model)
        cache_key = (provider_name, selected_model)
        if cache_key not in self._providers:
            self._providers[cache_key] = self._create(provider_name, selected_model)
        return self._providers[cache_key]

    def select(
        self,
        name: str | None = None,
        *,
        model: str | None = None,
        source: str = "application_default",
    ) -> ModelSelection:
        provider_name = self._canonical_name(name or self.config.default_provider)
        return ModelSelection(
            provider=provider_name,
            model=self.config.resolve_model(provider_name, model),
            source=source,
        )

    def fallback_chain(self, selection: ModelSelection) -> tuple[object, ...]:
        return tuple(
            self.get(selection.provider, model=model)
            for model in self.fallback_models(
                selection.provider,
                current_model=selection.model,
            )
        )

    def fallback_models(
        self,
        name: str | None = None,
        *,
        current_model: str | None = None,
    ) -> tuple[str, ...]:
        provider_name = self._canonical_name(name or self.config.default_provider)
        provider = self.config.providers.get(provider_name)
        if provider is None:
            return ()
        current = current_model or provider.model
        return tuple(model for model in provider.models if model != current)

    def next_fallback(
        self,
        name: str | None = None,
        *,
        current_model: str,
        attempted_models: set[str] | None = None,
    ):
        attempted = attempted_models or set()
        for model in self.fallback_models(name, current_model=current_model):
            if model not in attempted:
                return self.get(name, model=model)
        return None

    def clear_cache(self) -> None:
        self._providers.clear()

    def _create(self, provider_name: str, model: str):
        provider = self._factory(self.config, provider_name, model=model)
        gate = self._gates.setdefault(
            provider.name,
            asyncio.Semaphore(max(1, self.config.provider_max_concurrency)),
        )
        limited = ConcurrencyLimitedProvider(
            provider.provider if isinstance(provider, RetryingProvider) else provider,
            gate,
        )
        if isinstance(provider, RetryingProvider):
            return RetryingProvider(
                limited,
                max_retries=provider.max_retries,
                base_delay_seconds=provider.base_delay_seconds,
                max_delay_seconds=provider.max_delay_seconds,
            )
        return limited

    @staticmethod
    def _canonical_name(name: str) -> str:
        normalized = name.lower()
        return "openai" if normalized in {"openai-compatible", "remote"} else normalized
