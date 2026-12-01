import asyncio
import logging
import sqlite3
import time
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Annotated, Any

import httpx
from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import SecretStr, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from relayai import __version__
from relayai.config import Settings
from relayai.errors import UPSTREAM_ERRORS, ErrorCategory, GatewayError, ProviderError
from relayai.providers import build_providers
from relayai.providers.base import Provider
from relayai.router import Router, RouteTrace, Sleep
from relayai.scenarios import DEMO_TIMEOUT_SECONDS, SCENARIO_HEADER, SCENARIOS, Scenario
from relayai.schemas import (
    ChatRequest,
    ChatResponse,
    DataSource,
    ProviderName,
    ProviderResult,
    data_source,
)
from relayai.security import RateLimiter, keys_match
from relayai.store import RequestEvent, RequestStore

logger = logging.getLogger(__name__)

Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]

CHAT_REQUEST_DOCS = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {"type": "object"},
                "example": {"messages": [{"role": "user", "content": "Hello"}]},
            }
        },
    }
}


class AuthThrottledError(GatewayError):
    """Too many failed sign-ins. Never persisted, so it cannot be used to fill the disk."""


class Gateway:
    def __init__(
        self,
        settings: Settings,
        providers: Mapping[ProviderName, Provider],
        sleep: Sleep,
    ) -> None:
        self.settings = settings
        self.providers = providers
        self.store = RequestStore(settings.database_path)
        self._sleep = sleep
        self._router = Router(settings, providers, sleep=sleep)
        window = settings.rate_limit_window_seconds
        self._request_limiter = RateLimiter(settings.rate_limit_requests, window)
        self._auth_failure_limiter = RateLimiter(settings.auth_failure_limit, window)

    def authenticate(
        self, request: Request, credentials: HTTPAuthorizationCredentials | None, key: SecretStr
    ) -> None:
        token = credentials.credentials if credentials else ""
        if keys_match(token, key.get_secret_value()):
            return
        client = request.client.host if request.client else "unknown"
        wait = self._auth_failure_limiter.check(client)
        if wait is not None:
            raise AuthThrottledError(
                429,
                ErrorCategory.RATE_LIMITED,
                "Too many failed authentication attempts.",
                headers={"Retry-After": str(wait)},
            )
        raise GatewayError(
            401,
            ErrorCategory.AUTHENTICATION_FAILED,
            "A valid API key is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    async def complete_chat(
        self,
        request: Request,
        credentials: HTTPAuthorizationCredentials | None,
        trace: RouteTrace,
    ) -> ProviderResult:
        """Run the checks in order. The body is not read until the caller is authenticated."""
        self.authenticate(request, credentials, self.settings.gateway_api_key)
        name, scenario = self._find_scenario(request)
        self._enforce_rate_limit(exhausted=name == "rate_limit_exceeded")
        body = await read_body(request, self.settings.max_body_bytes)
        return await self._router_for(scenario).route(parse_chat_request(body), trace)

    def _find_scenario(self, request: Request) -> tuple[str | None, Scenario | None]:
        name = request.headers.get(SCENARIO_HEADER)
        if name is None:
            return None, None
        if not self.settings.demo_mode:
            raise GatewayError(
                403,
                ErrorCategory.INVALID_REQUEST,
                "Failure simulation is available only in demo mode.",
            )
        if name not in SCENARIOS:
            raise GatewayError(422, ErrorCategory.INVALID_REQUEST, "Unknown demo scenario.")
        return name, SCENARIOS[name]

    def _enforce_rate_limit(self, *, exhausted: bool) -> None:
        limiter = self._request_limiter
        if exhausted:
            limiter = RateLimiter(0, self.settings.rate_limit_window_seconds)
        wait = limiter.check("gateway")
        if wait is not None:
            raise GatewayError(
                429,
                ErrorCategory.RATE_LIMITED,
                "Too many requests.",
                headers={"Retry-After": str(wait)},
            )

    def _router_for(self, scenario: Scenario | None) -> Router:
        if scenario is None:
            return self._router
        return Router(
            self.settings,
            scenario.providers(),
            timeout_seconds=min(self.settings.request_timeout_seconds, DEMO_TIMEOUT_SECONDS),
            sleep=self._sleep,
        )

    async def record(self, event: RequestEvent) -> None:
        logger.info("request completed", extra={"event": event.model_dump()})
        try:
            await asyncio.to_thread(self.store.record, event)
        except sqlite3.Error:
            # The provider call already happened, so the caller should still get its result.
            logger.exception(
                "request metadata was not saved", extra={"event": {"request_id": event.request_id}}
            )

    async def check_health(self, name: ProviderName) -> dict[str, Any]:
        started = time.perf_counter()
        error: ErrorCategory | None = None
        try:
            async with asyncio.timeout(min(self.settings.request_timeout_seconds, 10)):
                await self.providers[name].check_health()
        except ProviderError as failure:
            error = failure.category
        except TimeoutError:
            error = ErrorCategory.UPSTREAM_TIMEOUT
        return {
            "provider": name,
            "source": data_source(name),
            "healthy": error is None,
            "error_category": error,
            "latency_ms": elapsed_ms(started),
        }


def elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)


async def read_body(request: Request, limit: int) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise GatewayError(413, ErrorCategory.INVALID_REQUEST, "The request body is too large.")
    return bytes(body)


def parse_chat_request(body: bytes) -> ChatRequest:
    try:
        return ChatRequest.model_validate_json(body)
    except ValidationError as error:
        issues = error.errors(include_input=False, include_url=False, include_context=False)
        malformed = issues[0]["type"] == "json_invalid"
        # "from None" drops the original error, which contains the submitted values.
        raise GatewayError(
            400 if malformed else 422,
            ErrorCategory.INVALID_REQUEST,
            "The request body is not valid JSON." if malformed else "The request is not valid.",
            details=describe_issues(issues),
        ) from None


def describe_issues(issues: Any) -> list[dict[str, str]]:
    return [
        {"field": ".".join(map(str, issue["loc"])) or "body", "issue": issue["msg"]}
        for issue in issues
    ]


def to_gateway_error(error: Exception) -> GatewayError:
    if isinstance(error, GatewayError):
        return error
    if isinstance(error, ProviderError):
        status_code, message = UPSTREAM_ERRORS[error.category]
        return GatewayError(status_code, error.category, message)
    return GatewayError(500, ErrorCategory.INTERNAL_ERROR, "The gateway had an internal error.")


def error_response(error: GatewayError, request_id: str) -> JSONResponse:
    content: dict[str, Any] = {
        "code": error.category,
        "message": error.message,
        "request_id": request_id,
    }
    if error.details:
        content["details"] = error.details
    return JSONResponse(
        {"error": content},
        status_code=error.status_code,
        headers={**error.headers, "X-Request-ID": request_id},
    )


def create_app(
    settings: Settings,
    providers: Mapping[ProviderName, Provider] | None = None,
    sleep: Sleep = asyncio.sleep,
) -> FastAPI:
    client = httpx.AsyncClient(timeout=settings.request_timeout_seconds, follow_redirects=False)
    gateway = Gateway(settings, providers or build_providers(settings, client), sleep)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await client.aclose()

    app = FastAPI(title="RelayAI", version=__version__, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)

    @app.exception_handler(GatewayError)
    async def handle_gateway_error(_: Request, error: GatewayError) -> JSONResponse:
        return error_response(error, str(uuid.uuid4()))

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, error: RequestValidationError) -> JSONResponse:
        invalid = GatewayError(
            422,
            ErrorCategory.INVALID_REQUEST,
            "The request is not valid.",
            details=describe_issues(error.errors()),
        )
        return error_response(invalid, str(uuid.uuid4()))

    async def require_admin(request: Request, credentials: Credentials) -> None:
        gateway.authenticate(request, credentials, settings.admin_api_key)

    admin_only = [Depends(require_admin)]

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/chat/completions", response_model=ChatResponse, openapi_extra=CHAT_REQUEST_DOCS)
    async def create_chat_completion(request: Request, credentials: Credentials) -> JSONResponse:
        request_id = str(uuid.uuid4())
        started = time.perf_counter()
        trace = RouteTrace()
        outcome: ProviderResult | GatewayError

        try:
            outcome = await gateway.complete_chat(request, credentials, trace)
        except AuthThrottledError:
            raise
        except Exception as error:
            outcome = to_gateway_error(error)
            if outcome.category is ErrorCategory.INTERNAL_ERROR:
                logger.exception("unexpected error", extra={"event": {"request_id": request_id}})

        event = RequestEvent(
            request_id=request_id,
            source=data_source(trace.provider),
            provider=trace.provider,
            model=trace.model,
            status_code=200,
            latency_ms=elapsed_ms(started),
            retry_count=trace.retry_count,
            failover_from=trace.failover_from,
        )
        if isinstance(outcome, GatewayError):
            event.status_code = outcome.status_code
            event.error_category = outcome.category
            await gateway.record(event)
            return error_response(outcome, request_id)

        if outcome.usage:
            event.input_tokens = outcome.usage.input_tokens
            event.output_tokens = outcome.usage.output_tokens
        await gateway.record(event)
        response = ChatResponse.model_validate(
            {
                **outcome.model_dump(),
                "request_id": request_id,
                "provider": event.provider,
                "model": event.model,
                "simulated": event.source == "mock",
                "retry_count": event.retry_count,
                "failover": event.failover_from is not None,
                "latency_ms": event.latency_ms,
            }
        )
        return JSONResponse(response.model_dump(), headers={"X-Request-ID": request_id})

    @app.get("/v1/admin/config", dependencies=admin_only)
    async def get_config() -> dict[str, Any]:
        return {
            "demo_mode": settings.demo_mode,
            "primary_provider": settings.primary_provider,
            "fallback_provider": settings.fallback_provider,
            "failover_authorized": settings.failover_authorized,
            "model_allowlist": settings.model_allowlist,
            "max_retries": settings.max_retries,
            "request_timeout_seconds": settings.request_timeout_seconds,
        }

    @app.get("/v1/admin/metrics", dependencies=admin_only)
    def get_metrics(source: DataSource | None = None) -> dict[str, Any]:
        return gateway.store.metrics(source)

    @app.get("/v1/admin/requests", dependencies=admin_only)
    def get_requests(
        limit: Annotated[int, Query(ge=1, le=500)] = 50, source: DataSource | None = None
    ) -> list[dict[str, Any]]:
        return gateway.store.recent(limit, source)

    @app.get("/v1/admin/providers/health", dependencies=admin_only)
    async def get_provider_health() -> list[dict[str, Any]]:
        checks = (gateway.check_health(name) for name in settings.model_allowlist)
        return list(await asyncio.gather(*checks))

    return app
