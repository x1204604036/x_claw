"""Provider-neutral web search and page extraction primitives."""

from .errors import (
    UnsafeWebUrlError,
    WebAuthenticationError,
    WebProviderError,
    WebRateLimitError,
    WebResponseError,
    WebTimeoutError,
)
from .models import (
    WebExtractFailure,
    WebExtractResponse,
    WebExtractResult,
    WebSearchResponse,
    WebSearchResult,
)
from .security import validate_public_http_url

__all__ = [
    "UnsafeWebUrlError",
    "WebAuthenticationError",
    "WebExtractFailure",
    "WebExtractResponse",
    "WebExtractResult",
    "WebProviderError",
    "WebRateLimitError",
    "WebResponseError",
    "WebSearchResponse",
    "WebSearchResult",
    "WebTimeoutError",
    "validate_public_http_url",
]
