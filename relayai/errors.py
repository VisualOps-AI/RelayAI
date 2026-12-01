from enum import StrEnum


class ErrorCategory(StrEnum):
    AUTHENTICATION_FAILED = "authentication_failed"
    RATE_LIMITED = "rate_limited"
    INVALID_REQUEST = "invalid_request"
    PROVIDER_NOT_ALLOWED = "provider_not_allowed"
    MODEL_NOT_ALLOWED = "model_not_allowed"

    UPSTREAM_TIMEOUT = "upstream_timeout"
    UPSTREAM_CONNECTION_FAILED = "upstream_connection_failed"
    UPSTREAM_CONNECTION_LOST = "upstream_connection_lost"
    UPSTREAM_UNAVAILABLE = "upstream_unavailable"
    UPSTREAM_RATE_LIMITED = "upstream_rate_limited"
    UPSTREAM_AUTH_FAILED = "upstream_auth_failed"
    UPSTREAM_REJECTED_REQUEST = "upstream_rejected_request"
    UPSTREAM_BAD_RESPONSE = "upstream_bad_response"
    ALL_PROVIDERS_UNAVAILABLE = "all_providers_unavailable"

    INTERNAL_ERROR = "internal_error"


# The provider may have processed, and billed for, a request that ended this way.
AMBIGUOUS_CATEGORIES = frozenset(
    {ErrorCategory.UPSTREAM_TIMEOUT, ErrorCategory.UPSTREAM_CONNECTION_LOST}
)

# The provider reported a transient failure, or never received the request.
RETRYABLE_CATEGORIES = frozenset(
    {
        ErrorCategory.UPSTREAM_CONNECTION_FAILED,
        ErrorCategory.UPSTREAM_UNAVAILABLE,
        ErrorCategory.UPSTREAM_RATE_LIMITED,
    }
)

FAILOVER_CATEGORIES = RETRYABLE_CATEGORIES | AMBIGUOUS_CATEGORIES

UPSTREAM_ERRORS: dict[ErrorCategory, tuple[int, str]] = {
    ErrorCategory.UPSTREAM_TIMEOUT: (504, "The AI provider did not respond in time."),
    ErrorCategory.UPSTREAM_CONNECTION_FAILED: (503, "The AI provider could not be reached."),
    ErrorCategory.UPSTREAM_CONNECTION_LOST: (
        502,
        "The connection to the AI provider was lost before it responded.",
    ),
    ErrorCategory.UPSTREAM_UNAVAILABLE: (503, "The AI provider is temporarily unavailable."),
    ErrorCategory.UPSTREAM_RATE_LIMITED: (503, "The AI provider is limiting requests."),
    ErrorCategory.UPSTREAM_AUTH_FAILED: (
        502,
        "The gateway could not authenticate with the AI provider.",
    ),
    ErrorCategory.UPSTREAM_REJECTED_REQUEST: (502, "The AI provider rejected the request."),
    ErrorCategory.UPSTREAM_BAD_RESPONSE: (
        502,
        "The AI provider returned a response the gateway could not read.",
    ),
    ErrorCategory.ALL_PROVIDERS_UNAVAILABLE: (503, "All configured AI providers failed."),
}


class ProviderError(Exception):
    """A provider call failed. Carries no upstream text, which could contain prompt data."""

    def __init__(
        self,
        category: ErrorCategory,
        *,
        upstream_status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(category.value)
        self.category = category
        self.upstream_status = upstream_status
        self.retry_after = retry_after


class GatewayError(Exception):
    """An error whose status and message are safe to return to the caller."""

    def __init__(
        self,
        status_code: int,
        category: ErrorCategory,
        message: str,
        *,
        details: list[dict[str, str]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(category.value)
        self.status_code = status_code
        self.category = category
        self.message = message
        self.details = details
        self.headers = headers or {}
