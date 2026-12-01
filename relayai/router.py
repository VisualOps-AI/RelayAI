import asyncio
import logging
import random
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from relayai.config import Settings
from relayai.errors import (
    AMBIGUOUS_CATEGORIES,
    FAILOVER_CATEGORIES,
    RETRYABLE_CATEGORIES,
    ErrorCategory,
    GatewayError,
    ProviderError,
)
from relayai.providers.base import Provider
from relayai.schemas import ChatRequest, ProviderName, ProviderResult

logger = logging.getLogger(__name__)

Sleep = Callable[[float], Awaitable[None]]


@dataclass
class RouteTrace:
    """What the router did. Filled in as it works, so it is also valid after a failure."""

    provider: ProviderName | None = None
    model: str | None = None
    retry_count: int = 0
    failover_from: ProviderName | None = None


class Router:
    def __init__(
        self,
        settings: Settings,
        providers: Mapping[ProviderName, Provider],
        *,
        timeout_seconds: float | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._providers = providers
        self._timeout = timeout_seconds or settings.request_timeout_seconds
        self._sleep = sleep

    async def route(self, request: ChatRequest, trace: RouteTrace) -> ProviderResult:
        provider, model = self._select_target(request)
        fallback = None if request.provider else self._settings.authorized_fallback

        try:
            return await self._call_with_retries(provider, model, request, trace)
        except ProviderError as error:
            if fallback is None or error.category not in FAILOVER_CATEGORIES:
                raise
            logger.warning(
                "failing over",
                extra={"event": {"from": provider, "to": fallback, "reason": error.category}},
            )

        trace.failover_from = provider
        fallback_model = self._settings.model_allowlist[fallback][0]
        try:
            return await self._call_with_retries(fallback, fallback_model, request, trace)
        except ProviderError as error:
            raise ProviderError(ErrorCategory.ALL_PROVIDERS_UNAVAILABLE) from error

    def _select_target(self, request: ChatRequest) -> tuple[ProviderName, str]:
        provider = request.provider or self._settings.primary_provider
        allowed_models = self._settings.model_allowlist.get(provider)
        if allowed_models is None:
            raise GatewayError(
                403, ErrorCategory.PROVIDER_NOT_ALLOWED, "This provider is not allowed."
            )
        model = request.model or allowed_models[0]
        if model not in allowed_models:
            raise GatewayError(
                403,
                ErrorCategory.MODEL_NOT_ALLOWED,
                "This model is not allowed for the selected provider.",
            )
        return provider, model

    async def _call_with_retries(
        self,
        provider: ProviderName,
        model: str,
        request: ChatRequest,
        trace: RouteTrace,
    ) -> ProviderResult:
        trace.provider, trace.model = provider, model
        attempt = 0
        while True:
            try:
                return await self._call_once(provider, model, request)
            except ProviderError as error:
                delay = self._retry_delay(error, attempt)
                logger.warning(
                    "provider attempt failed",
                    extra={
                        "event": {
                            "provider": provider,
                            "model": model,
                            "attempt": attempt + 1,
                            "category": error.category,
                            "upstream_status": error.upstream_status,
                            "retry_in_seconds": delay,
                        }
                    },
                )
                if delay is None:
                    raise
            await self._sleep(delay)
            attempt += 1
            trace.retry_count += 1

    async def _call_once(
        self, provider: ProviderName, model: str, request: ChatRequest
    ) -> ProviderResult:
        # HTTPX timeouts apply to each network operation. This one covers the whole attempt.
        try:
            async with asyncio.timeout(self._timeout):
                return await self._providers[provider].complete(request, model)
        except TimeoutError as error:
            raise ProviderError(ErrorCategory.UPSTREAM_TIMEOUT) from error

    def _retry_delay(self, error: ProviderError, attempt: int) -> float | None:
        """Return the seconds to wait before retrying, or None to stop."""
        retryable = error.category in RETRYABLE_CATEGORIES or (
            self._settings.retry_ambiguous_failures and error.category in AMBIGUOUS_CATEGORIES
        )
        if not retryable or attempt >= self._settings.max_retries:
            return None

        longest = self._settings.backoff_max_seconds
        if error.retry_after is not None and error.retry_after > longest:
            return None
        backoff = min(self._settings.backoff_base_seconds * 2**attempt, longest)
        jittered = backoff * random.uniform(0.5, 1.0)  # noqa: S311 - not security related
        return max(jittered, error.retry_after or 0.0)
