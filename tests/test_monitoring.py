import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.conftest import ADMIN_AUTH, CHAT_BODY, CHAT_URL, GATEWAY_AUTH, MakeClient

from relayai.errors import ErrorCategory, ProviderError
from relayai.providers.mock import MockProvider
from relayai.scenarios import SCENARIO_HEADER, SCENARIOS
from relayai.store import RequestEvent, RequestStore


def event(request_id: str, **fields: Any) -> RequestEvent:
    values: dict[str, Any] = {
        "request_id": request_id,
        "source": "mock",
        "provider": "mock",
        "model": "mock-standard",
        "status_code": 200,
        "latency_ms": 10.0,
    }
    return RequestEvent(**(values | fields))


@pytest.fixture
def store(tmp_path: Path) -> RequestStore:
    return RequestStore(str(tmp_path / "nested" / "events.db"))


def test_empty_store_reports_unknown_values_instead_of_zero(store: RequestStore) -> None:
    metrics = store.metrics()
    assert metrics["total"] == 0
    for name in ("success_rate", "failure_rate", "avg_latency_ms", "input_tokens"):
        assert metrics[name] is None


def test_metrics_are_calculated_from_recorded_rows(store: RequestStore) -> None:
    store.record(event("1", latency_ms=10))
    store.record(event("2", provider="mock-backup", failover_from="mock", retry_count=2))
    store.record(
        event("3", source="real", provider="openai", latency_ms=40, input_tokens=5, output_tokens=0)
    )
    store.record(
        event(
            "4",
            source="none",
            provider=None,
            model=None,
            status_code=401,
            latency_ms=0.1,
            error_category="authentication_failed",
        )
    )

    metrics = store.metrics()
    assert (metrics["total"], metrics["succeeded"], metrics["failed"]) == (4, 3, 1)
    assert (metrics["success_rate"], metrics["failure_rate"]) == (0.75, 0.25)
    assert metrics["rejected_by_gateway"] == 1
    assert metrics["avg_latency_ms"] == 20, "gateway rejections must not lower the average"
    assert (metrics["retries"], metrics["failovers"], metrics["successful_failovers"]) == (2, 1, 1)
    assert (metrics["input_tokens"], metrics["output_tokens"]) == (5, 0)
    assert metrics["requests_with_usage"] == 1
    assert [row["provider"] for row in metrics["providers"]] == ["mock", "mock-backup", "openai"]
    assert metrics["errors"] == [{"category": "authentication_failed", "total": 1}]


def test_mock_and_real_data_can_be_separated(store: RequestStore) -> None:
    store.record(event("1"))
    store.record(event("2", source="real", provider="openai", input_tokens=5))

    assert store.metrics("mock")["input_tokens"] is None
    assert store.metrics("real")["input_tokens"] == 5
    assert [row["request_id"] for row in store.recent(10, "real")] == ["2"]


def test_recent_events_are_newest_first_and_persist(store: RequestStore, tmp_path: Path) -> None:
    for number in range(3):
        store.record(event(str(number)))
    reopened = RequestStore(str(tmp_path / "nested" / "events.db"))
    assert [row["request_id"] for row in reopened.recent(2)] == ["2", "1"]


def test_schema_has_no_column_for_prompts_or_credentials(
    store: RequestStore, tmp_path: Path
) -> None:
    with closing(sqlite3.connect(tmp_path / "nested" / "events.db")) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(requests)")}
    assert columns == {"id", *RequestEvent.model_fields}


@pytest.mark.anyio
async def test_api_requests_are_recorded_with_routing_details(make_client: MakeClient) -> None:
    providers = {
        "mock": MockProvider("mock", ("outage",)),
        "mock-backup": MockProvider("mock-backup"),
    }
    async with make_client(providers) as client:
        response = await client.post(CHAT_URL, json=CHAT_BODY, headers=GATEWAY_AUTH)
        rows = (await client.get("/v1/admin/requests", headers=ADMIN_AUTH)).json()

    row = rows[0]
    assert len(rows) == 1
    assert row["request_id"] == response.json()["request_id"]
    assert (row["provider"], row["model"]) == ("mock-backup", "mock-standard")
    assert (row["source"], row["status_code"], row["retry_count"]) == ("mock", 200, 2)
    assert (row["failover"], row["failover_from"]) == (True, "mock")
    assert (row["input_tokens"], row["output_tokens"]) == (None, None)
    assert row["latency_ms"] > 0
    assert row["created_at"].endswith("+00:00")


@pytest.mark.anyio
async def test_provider_health_reports_failures(make_client: MakeClient) -> None:
    class DownProvider(MockProvider):
        async def check_health(self) -> None:
            raise ProviderError(ErrorCategory.UPSTREAM_AUTH_FAILED)

    providers = {"mock": MockProvider("mock"), "mock-backup": DownProvider("mock-backup")}
    async with make_client(providers) as client:
        response = await client.get("/v1/admin/providers/health", headers=ADMIN_AUTH)
    assert [
        (row["provider"], row["healthy"], row["error_category"]) for row in response.json()
    ] == [
        ("mock", True, None),
        ("mock-backup", False, "upstream_auth_failed"),
    ]


async def send_scenario(client: httpx.AsyncClient, name: str) -> httpx.Response:
    headers = {**GATEWAY_AUTH, SCENARIO_HEADER: name}
    if name == "invalid_api_key":
        headers["Authorization"] = "Bearer wrong-key"
    if name == "malformed_request":
        return await client.post(CHAT_URL, content=b"{", headers=headers)
    pinned = {"provider": "mock"} if SCENARIOS[name].pin_primary else {}
    return await client.post(CHAT_URL, json=CHAT_BODY | pinned, headers=headers)


@pytest.mark.anyio
@pytest.mark.parametrize("name", SCENARIOS)
async def test_scenarios_are_repeatable_and_recorded(make_client: MakeClient, name: str) -> None:
    scenario = SCENARIOS[name]
    async with make_client(request_timeout_seconds=0.05) as client:
        responses = [await send_scenario(client, name) for _ in range(2)]
        metrics = (await client.get("/v1/admin/metrics", headers=ADMIN_AUTH)).json()

    for response in responses:
        assert response.status_code == scenario.expected_status
        assert response.json().get("error", {}).get("code") == scenario.expected_error
    assert metrics["total"] == 2


@pytest.mark.anyio
async def test_scenarios_do_not_bypass_failover_authorization(make_client: MakeClient) -> None:
    async with make_client(failover_authorized=False) as client:
        response = await send_scenario(client, "authorized_fallback")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_unavailable"


@pytest.mark.anyio
async def test_scenarios_are_refused_outside_demo_mode(make_client: MakeClient) -> None:
    provider = MockProvider("mock")
    async with make_client({"mock": provider}, demo_mode=False) as client:
        response = await send_scenario(client, "success")
    assert response.status_code == 403
    assert provider.calls == 0
