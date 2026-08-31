"""Errors exposed by web providers without leaking credentials."""


class WebProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class WebAuthenticationError(WebProviderError):
    pass


class WebRateLimitError(WebProviderError):
    pass


class WebTimeoutError(WebProviderError):
    pass


class WebResponseError(WebProviderError):
    pass


class UnsafeWebUrlError(ValueError):
    pass
