from __future__ import annotations


class ProviderError(RuntimeError):
    category = "provider"

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        status_code: int | None = None,
        attempts: int = 1,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code
        self.attempts = attempts


class ProviderAuthenticationError(ProviderError):
    category = "authentication"


class ProviderRateLimitError(ProviderError):
    category = "rate_limit"


class ProviderTimeoutError(ProviderError):
    category = "timeout"


class ProviderConnectionError(ProviderError):
    category = "connection"


class ProviderResponseError(ProviderError):
    category = "response"
