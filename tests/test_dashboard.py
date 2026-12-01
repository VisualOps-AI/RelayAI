import asyncio
import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import streamlit as st
from fastapi import FastAPI
from streamlit.testing.v1 import AppTest

from relayai.main import create_app
from tests.conftest import ADMIN_KEY, GATEWAY_KEY, MakeSettings, RecordingSleep

APP_PATH = str(Path(__file__).parents[1] / "dashboard" / "app.py")

OpenDashboard = Callable[..., AppTest]


def connect_to(app: FastAPI) -> httpx.MockTransport:
    """Let the dashboard's synchronous client call an in-process gateway."""

    async def forward(request: httpx.Request) -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client:
            response = await client.request(
                request.method, request.url, headers=request.headers, content=request.content
            )
        return httpx.Response(response.status_code, content=response.content)

    return httpx.MockTransport(lambda request: asyncio.run(forward(request)))


@pytest.fixture
def open_dashboard(
    make_settings: MakeSettings, sleep: RecordingSleep, monkeypatch: pytest.MonkeyPatch
) -> OpenDashboard:
    def open_page(admin_key: str = ADMIN_KEY, **overrides: object) -> AppTest:
        settings = make_settings(request_timeout_seconds=0.05, **overrides)
        client = httpx.Client(
            transport=connect_to(create_app(settings, sleep=sleep)), base_url="http://localhost"
        )
        monkeypatch.setattr(httpx, "Client", lambda **_: client)
        st.cache_resource.clear()

        page = AppTest.from_file(APP_PATH, default_timeout=30).run()
        page.text_input[0].set_value(admin_key)
        return click(page, "Sign in")

    return open_page


def click(page: AppTest, label: str) -> AppTest:
    button = next(button for button in page.button if button.label == label)
    page = button.click().run()
    assert not page.exception
    return page


def metric(page: AppTest, label: str) -> str:
    return next(item.value for item in page.metric if item.label == label)


@pytest.mark.parametrize("key", ["wrong-key", GATEWAY_KEY])
def test_nothing_is_shown_without_the_admin_key(open_dashboard: OpenDashboard, key: str) -> None:
    page = open_dashboard(admin_key=key)
    assert [error.value for error in page.error] == ["That admin key isn't correct."]
    assert not page.metric
    assert not page.tabs


def test_empty_dashboard_does_not_invent_values(open_dashboard: OpenDashboard) -> None:
    page = open_dashboard()
    assert metric(page, "Total requests") == "0"
    assert metric(page, "Success rate") == "No data"
    assert metric(page, "Input tokens") == "Not reported"


def test_test_request_is_labelled_mock_and_updates_metrics(open_dashboard: OpenDashboard) -> None:
    page = open_dashboard()
    page.text_input(key="gateway_key").set_value(GATEWAY_KEY)
    page = click(page, "Send request")

    notices = [notice.value for notice in page.info]
    assert any("Mock response" in notice for notice in notices)
    assert any("Mock data" in notice for notice in notices)
    assert metric(page, "Total requests") == "1"
    assert metric(page, "Success rate") == "100.0%"
    assert metric(page, "Input tokens") == "Not reported"


def test_running_all_scenarios_gives_the_expected_metrics(open_dashboard: OpenDashboard) -> None:
    page = open_dashboard()
    page.text_input(key="demo_key").set_value(GATEWAY_KEY)
    page = click(page, "Run")

    results = page.session_state["scenario_results"]
    assert [row["Result"] for row in results] == ["As expected"] * 8
    assert metric(page, "Total requests") == "8"
    assert metric(page, "Success rate") == "37.5%"
    assert metric(page, "Failure rate") == "62.5%"
    assert metric(page, "Retries") == "7"
    assert metric(page, "Failovers") == "2"


def test_chart_padding_is_set_for_each_side(open_dashboard: OpenDashboard) -> None:
    """Streamlit's browser code crashes on a single number, which AppTest can't detect."""
    page = open_dashboard()
    page.text_input(key="demo_key").set_value(GATEWAY_KEY)
    page = click(page, "Run")

    specs = [json.loads(chart.proto.spec) for chart in page.get("vega_lite_chart")]
    assert len(specs) == 2
    for spec in specs:
        assert set(spec["padding"]) == {"left", "right", "top", "bottom"}


def test_health_check_shows_each_provider(open_dashboard: OpenDashboard) -> None:
    page = click(open_dashboard(), "Check providers")
    text = " ".join(item.value for item in page.markdown)
    assert "**mock** · MOCK" in text
    assert "**mock-backup** · MOCK" in text


def test_scenarios_are_hidden_outside_demo_mode(open_dashboard: OpenDashboard) -> None:
    page = open_dashboard(demo_mode=False)
    assert "Run" not in [button.label for button in page.button]


def test_signing_out_clears_the_session(open_dashboard: OpenDashboard) -> None:
    page = click(open_dashboard(), "Sign out")
    assert not page.metric
    assert "admin_key" not in page.session_state
