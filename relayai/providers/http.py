from abc import ABC, abstractmethod
from typing import Any

import httpx

from relayai.errors import ErrorCategory, ProviderError
from relayai.schemas import ChatRequest, ProviderResult


class HttpProvider(ABC):
    """Shared HTTP and error handling. Subclasses translate one provider's wire format."""

    # Fixed in code: neither callers nor configuration can redirect upstream traffic.
    base_url: str
    completion_path: str

    def __init__(self, client: httpx.AsyncClient, headers: dict[str, str]) -> None:
        self._client = client
        self._headers = headers

    @abstractmethod
    def build_payload(self, request: ChatRequest, model: str) -> dict[str, Any]: ...

    @abstractmethod
    def parse(self, data: dict[str, Any]) -> ProviderResult: ...

    async def complete(self, request: ChatRequest, model: str) -> ProviderResult:
        response = await self._send(
            "POST", self.completion_path, self.build_payload(request, model)
        )
        try:
            return self.parse(response.json())
        # Pydantic's ValidationError and JSONDecodeError are both ValueErrors.
        except (ValueError, LookupError, TypeError, AttributeError) as error:
            raise ProviderError(ErrorCategory.UPSTREAM_BAD_RESPONSE, upstream_status=200) from error

    async def check_health(self) -> None:
        """List models, which checks connectivity and the API key without using tokens."""
        await self._send("GET", "/v1/models")

    async def _send(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> httpx.Response:
        try:
            response = await self._client.request(
                method, f"{self.base_url}{path}", headers=self._headers, json=payload
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as error:
            raise ProviderError(ErrorCategory.UPSTREAM_CONNECTION_FAILED) from error
        except httpx.TimeoutException as error:
            raise ProviderError(ErrorCategory.UPSTREAM_TIMEOUT) from error
        except httpx.RequestError as error:
            raise ProviderError(ErrorCategory.UPSTREAM_CONNECTION_LOST) from error

        if response.status_code != 200:
            raise ProviderError(
                categorize_status(response.status_code),
                upstream_status=response.status_code,
                retry_after=parse_retry_after(response.headers.get("retry-after")),
            )
        return response


def categorize_status(status: int) -> ErrorCategory:
    if status in (401, 403):
        return ErrorCategory.UPSTREAM_AUTH_FAILED
    if status in (408, 504):
        return ErrorCategory.UPSTREAM_TIMEOUT
    if status == 429:
        return ErrorCategory.UPSTREAM_RATE_LIMITED
    if 400 <= status < 500:
        return ErrorCategory.UPSTREAM_REJECTED_REQUEST
    if status >= 500:
        return ErrorCategory.UPSTREAM_UNAVAILABLE
    return ErrorCategory.UPSTREAM_BAD_RESPONSE


def parse_retry_after(value: str | None) -> float | None:
    """Read a delay in seconds. The HTTP-date form is ignored."""
    return float(value) if value and value.isascii() and value.isdigit() else None
