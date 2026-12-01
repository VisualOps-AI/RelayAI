import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from relayai.errors import ErrorCategory, ProviderError
from relayai.main import create_app
from relayai.providers.anthropic import AnthropicProvider
from relayai.providers.http import HttpProvider, parse_retry_after
from relayai.providers.openai import OpenAIProvider
from relayai.schemas import ChatRequest
from tests.conftest import (
    ADMIN_AUTH,
    ANTHROPIC_KEY,
    CHAT_BODY,
    CHAT_URL,
    GATEWAY_AUTH,
    GATEWAY_KEY,
    OPENAI_KEY,
    MakeSettings,
)

pytestmark = pytest.mark.anyio

C = ErrorCategory

REQUEST = ChatRequest.model_validate(
    {
        "messages": [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Hello"},
        ],
        "max_tokens": 50,
    }
)

OPENAI_OK: dict[str, Any] = {
    "choices": [{"message": {"content": "Hi", "refusal": None}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 12, "completion_tokens": 3},
}
ANTHROPIC_OK: dict[str, Any] = {
    "content": [
        {"type": "thinking", "thinking": ""},
        {"type": "text", "text": "Hi "},
        {"type": "text", "text": "there"},
    ],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 10, "output_tokens": 4},
}

Handler = Callable[[httpx.Request], httpx.Response]


def fake_upstream(handler: Handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def replying(status: int = 200, **kwargs: Any) -> httpx.AsyncClient:
    return fake_upstream(lambda _: httpx.Response(status, **kwargs))


async def test_openai_request_and_response() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=OPENAI_OK)

    result = await OpenAIProvider(fake_upstream(handler), OPENAI_KEY).complete(REQUEST, "model-x")

    assert str(seen[0].url) == "https://api.openai.com/v1/chat/completions"
    assert seen[0].headers["authorization"] == f"Bearer {OPENAI_KEY}"
    assert json.loads(seen[0].content) == {
        "model": "model-x",
        "messages": [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Hello"},
        ],
        "max_completion_tokens": 50,
    }
    assert result.model_dump() == {
        "content": "Hi",
        "finish_reason": "stop",
        "usage": {"input_tokens": 12, "output_tokens": 3},
    }


async def test_anthropic_request_and_response() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=ANTHROPIC_OK)

    provider = AnthropicProvider(fake_upstream(handler), ANTHROPIC_KEY)
    result = await provider.complete(REQUEST, "model-y")

    assert str(seen[0].url) == "https://api.anthropic.com/v1/messages"
    assert seen[0].headers["x-api-key"] == ANTHROPIC_KEY
    assert seen[0].headers["anthropic-version"] == "2026-10-21"
    assert json.loads(seen[0].content) == {
        "model": "model-y",
        "max_tokens": 50,
        "system": "Be brief.",
        "messages": [{"role": "user", "content": "Hello"}],
    }
    assert result.model_dump() == {
        "content": "Hi there",
        "finish_reason": "stop",
        "usage": {"input_tokens": 10, "output_tokens": 4},
    }


@pytest.mark.parametrize(
    ("provider_class", "body"),
    [(OpenAIProvider, OPENAI_OK), (AnthropicProvider, ANTHROPIC_OK)],
)
async def test_missing_usage_stays_unknown(
    provider_class: type[OpenAIProvider] | type[AnthropicProvider], body: dict[str, Any]
) -> None:
    without_usage = {key: value for key, value in body.items() if key != "usage"}
    result = await provider_class(replying(json=without_usage), "key").complete(REQUEST, "m")
    assert result.usage is None


async def test_refusals_are_results_not_errors() -> None:
    openai_body = {
        "choices": [{"message": {"content": None, "refusal": "No."}, "finish_reason": "stop"}]
    }
    anthropic_body = {"content": [], "stop_reason": "refusal"}

    openai = await OpenAIProvider(replying(json=openai_body), "key").complete(REQUEST, "m")
    anthropic = await AnthropicProvider(replying(json=anthropic_body), "key").complete(REQUEST, "m")

    assert (openai.content, openai.finish_reason) == ("No.", "content_filter")
    assert (anthropic.content, anthropic.finish_reason) == ("", "content_filter")


@pytest.mark.parametrize(
    ("status", "category"),
    [
        (302, C.UPSTREAM_BAD_RESPONSE),
        (400, C.UPSTREAM_REJECTED_REQUEST),
        (401, C.UPSTREAM_AUTH_FAILED),
        (403, C.UPSTREAM_AUTH_FAILED),
        (404, C.UPSTREAM_REJECTED_REQUEST),
        (408, C.UPSTREAM_TIMEOUT),
        (429, C.UPSTREAM_RATE_LIMITED),
        (500, C.UPSTREAM_UNAVAILABLE),
        (504, C.UPSTREAM_TIMEOUT),
        (529, C.UPSTREAM_UNAVAILABLE),
    ],
)
async def test_upstream_statuses_are_categorized(status: int, category: ErrorCategory) -> None:
    client = replying(status, headers={"Retry-After": "7"}, text="UPSTREAM-PRIVATE-TEXT")
    with pytest.raises(ProviderError) as caught:
        await OpenAIProvider(client, "key").complete(REQUEST, "m")
    assert (caught.value.category, caught.value.upstream_status) == (category, status)
    assert caught.value.retry_after == 7
    assert "UPSTREAM-PRIVATE-TEXT" not in str(caught.value)


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (httpx.ConnectError("x"), C.UPSTREAM_CONNECTION_FAILED),
        (httpx.ConnectTimeout("x"), C.UPSTREAM_CONNECTION_FAILED),
        (httpx.ReadTimeout("x"), C.UPSTREAM_TIMEOUT),
        (httpx.ReadError("x"), C.UPSTREAM_CONNECTION_LOST),
        (httpx.RemoteProtocolError("x"), C.UPSTREAM_CONNECTION_LOST),
    ],
)
async def test_network_errors_are_categorized(error: Exception, category: ErrorCategory) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(ProviderError) as caught:
        await AnthropicProvider(fake_upstream(handler), "key").complete(REQUEST, "m")
    assert caught.value.category is category


@pytest.mark.parametrize("body", [b"not json", b"[]", b"{}", b'{"choices":[],"content":[1]}'])
@pytest.mark.parametrize("provider_class", [OpenAIProvider, AnthropicProvider])
async def test_unreadable_success_responses_are_rejected(
    provider_class: type[OpenAIProvider] | type[AnthropicProvider], body: bytes
) -> None:
    with pytest.raises(ProviderError) as caught:
        await provider_class(replying(content=body), "key").complete(REQUEST, "m")
    assert caught.value.category is C.UPSTREAM_BAD_RESPONSE


async def test_health_check_lists_models_and_sends_no_prompt() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": []})

    client = fake_upstream(handler)
    providers: list[HttpProvider] = [
        OpenAIProvider(client, "key"),
        AnthropicProvider(client, "key"),
    ]
    for provider in providers:
        await provider.check_health()
    assert [(r.method, r.url.path, r.content) for r in seen] == [("GET", "/v1/models", b"")] * 2


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("3", 3.0),
        (None, None),
        ("-1", None),
        ("nan", None),
        ("Wed, 21 Oct 2026 07:28:00 GMT", None),
    ],
)
def test_retry_after_accepts_only_whole_seconds(value: str | None, expected: float | None) -> None:
    assert parse_retry_after(value) == expected


async def test_real_provider_requests_are_recorded_as_real(make_settings: MakeSettings) -> None:
    """Runs the whole gateway with a faked upstream, so nothing reaches the network."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=OPENAI_OK)

    settings = make_settings(
        demo_mode=False,
        failover_authorized=False,
        fallback_provider=None,
        primary_provider="openai",
        openai_api_key=OPENAI_KEY,
        model_allowlist={"openai": ["model-x"]},
    )
    provider = OpenAIProvider(fake_upstream(handler), OPENAI_KEY)
    app = create_app(settings, {"openai": provider})
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        response = await client.post(CHAT_URL, json=CHAT_BODY, headers=GATEWAY_AUTH)
        metrics = (await client.get("/v1/admin/metrics?source=real", headers=ADMIN_AUTH)).json()

    assert response.json()["simulated"] is False
    assert GATEWAY_KEY not in str(seen[0].headers), "the caller's key must not be forwarded"
    assert (metrics["total"], metrics["input_tokens"], metrics["output_tokens"]) == (1, 12, 3)
