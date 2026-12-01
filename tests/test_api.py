import sqlite3
from typing import Any

import pytest

from relayai.providers.mock import MockProvider
from relayai.schemas import ChatRequest, ProviderResult
from tests.conftest import (
    ADMIN_AUTH,
    ADMIN_KEY,
    CHAT_BODY,
    CHAT_URL,
    GATEWAY_AUTH,
    GATEWAY_KEY,
    MakeClient,
)

pytestmark = pytest.mark.anyio

USER = {"role": "user", "content": "Hello"}


async def test_mock_response_is_deterministic_and_labelled(make_client: MakeClient) -> None:
    async with make_client() as client:
        first = await client.post(CHAT_URL, json=CHAT_BODY, headers=GATEWAY_AUTH)
        second = await client.post(CHAT_URL, json=CHAT_BODY, headers=GATEWAY_AUTH)

    body = first.json()
    assert first.status_code == 200
    assert body["content"] == second.json()["content"]
    assert (body["provider"], body["model"]) == ("mock", "mock-standard")
    assert body["simulated"] is True
    assert body["usage"] is None
    assert body["request_id"] == first.headers["X-Request-ID"]
    assert body["request_id"] != second.json()["request_id"]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"messages": []},
        {"messages": [{"role": "user", "content": "   "}]},
        {"messages": [{"role": "robot", "content": "Hello"}]},
        {"messages": [{"role": "user", "content": "x" * 20_001}]},
        {"messages": [{"role": "assistant", "content": "Hello"}]},
        {"messages": [USER, {"role": "system", "content": "Late"}, USER]},
        {"messages": [USER], "max_tokens": 0},
        {"messages": [USER], "max_tokens": "100"},
        {"messages": [USER], "provider": "unknown"},
        {"messages": [USER], "base_url": "https://attacker.example"},
    ],
)
async def test_invalid_requests_are_rejected(make_client: MakeClient, body: dict[str, Any]) -> None:
    async with make_client() as client:
        response = await client.post(CHAT_URL, json=body, headers=GATEWAY_AUTH)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


async def test_validation_errors_do_not_repeat_submitted_values(make_client: MakeClient) -> None:
    body = {"messages": [{"role": "PRIVATE-ROLE", "content": "PRIVATE-PROMPT"}]}
    async with make_client() as client:
        response = await client.post(CHAT_URL, json=body, headers=GATEWAY_AUTH)
    assert response.status_code == 422
    assert "PRIVATE" not in response.text


async def test_malformed_json_returns_400(make_client: MakeClient) -> None:
    async with make_client() as client:
        response = await client.post(CHAT_URL, content=b"{", headers=GATEWAY_AUTH)
    assert response.status_code == 400


async def test_oversized_body_returns_413(make_client: MakeClient) -> None:
    async with make_client(max_body_bytes=1024) as client:
        response = await client.post(CHAT_URL, content=b"x" * 1025, headers=GATEWAY_AUTH)
    assert response.status_code == 413


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": f"Basic {GATEWAY_KEY}"},
        {"Authorization": f"Bearer {ADMIN_KEY}"},
    ],
)
async def test_chat_requires_the_gateway_key(
    make_client: MakeClient, headers: dict[str, str]
) -> None:
    async with make_client() as client:
        response = await client.post(CHAT_URL, json=CHAT_BODY, headers=headers)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


async def test_authentication_runs_before_body_parsing(make_client: MakeClient) -> None:
    async with make_client() as client:
        response = await client.post(CHAT_URL, content=b"{")
    assert response.status_code == 401


@pytest.mark.parametrize("path", ["config", "metrics", "requests", "providers/health"])
async def test_admin_endpoints_require_the_admin_key(make_client: MakeClient, path: str) -> None:
    async with make_client() as client:
        missing = await client.get(f"/v1/admin/{path}")
        wrong = await client.get(f"/v1/admin/{path}", headers=GATEWAY_AUTH)
        allowed = await client.get(f"/v1/admin/{path}", headers=ADMIN_AUTH)
    assert (missing.status_code, wrong.status_code, allowed.status_code) == (401, 401, 200)


async def test_admin_config_contains_no_secrets(make_client: MakeClient) -> None:
    async with make_client() as client:
        response = await client.get("/v1/admin/config", headers=ADMIN_AUTH)
    assert GATEWAY_KEY not in response.text
    assert ADMIN_KEY not in response.text


async def test_admin_query_errors_use_the_standard_shape(make_client: MakeClient) -> None:
    async with make_client() as client:
        response = await client.get("/v1/admin/requests?limit=PRIVATE", headers=ADMIN_AUTH)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert "PRIVATE" not in response.text


async def test_unknown_host_header_is_rejected(make_client: MakeClient) -> None:
    async with make_client() as client:
        response = await client.get("/health", headers={"Host": "attacker.example"})
    assert response.status_code == 400


async def test_rate_limit_returns_429_and_retry_after(make_client: MakeClient) -> None:
    async with make_client(rate_limit_requests=2) as client:
        allowed = [
            await client.post(CHAT_URL, json=CHAT_BODY, headers=GATEWAY_AUTH) for _ in range(2)
        ]
        limited = await client.post(CHAT_URL, json=CHAT_BODY, headers=GATEWAY_AUTH)
    assert [response.status_code for response in allowed] == [200, 200]
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) >= 1


async def test_failed_sign_ins_are_throttled_but_valid_keys_still_work(
    make_client: MakeClient,
) -> None:
    async with make_client(auth_failure_limit=2) as client:
        rejected = [await client.post(CHAT_URL, json=CHAT_BODY) for _ in range(4)]
        valid = await client.post(CHAT_URL, json=CHAT_BODY, headers=GATEWAY_AUTH)
        metrics = (await client.get("/v1/admin/metrics", headers=ADMIN_AUTH)).json()
    assert [response.status_code for response in rejected] == [401, 401, 429, 429]
    assert valid.status_code == 200
    assert metrics["total"] == 3, "throttled sign-ins must not be stored"


async def test_unexpected_errors_are_recorded_but_hidden_from_callers(
    make_client: MakeClient,
) -> None:
    class BrokenProvider(MockProvider):
        async def complete(self, request: ChatRequest, model: str) -> ProviderResult:
            raise RuntimeError("SECRET-INTERNAL-DETAIL")

    async with make_client({"mock": BrokenProvider("mock")}) as client:
        response = await client.post(CHAT_URL, json=CHAT_BODY, headers=GATEWAY_AUTH)
        events = (await client.get("/v1/admin/requests", headers=ADMIN_AUTH)).json()

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "SECRET-INTERNAL-DETAIL" not in response.text
    assert events[0]["error_category"] == "internal_error"


async def test_response_survives_a_storage_failure(
    make_client: MakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    async with make_client() as client:
        monkeypatch.setattr("relayai.store.RequestStore.record", fail)
        response = await client.post(CHAT_URL, json=CHAT_BODY, headers=GATEWAY_AUTH)
    assert response.status_code == 200
