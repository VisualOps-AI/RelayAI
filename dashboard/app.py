"""RelayAI dashboard. It reads everything from the gateway API and stores no keys on disk."""

import os
from typing import Any

import altair as alt
import httpx
import streamlit as st

from relayai.demo import CLIENT_TIMEOUT_SECONDS, DEFAULT_GATEWAY_URL, run_scenario
from relayai.scenarios import SCENARIOS
from relayai.schemas import MOCK_PROVIDERS

GATEWAY_URL = os.environ.get("RELAY_GATEWAY_URL", DEFAULT_GATEWAY_URL)

SUCCEEDED_COLOR = "#3987e5"
FAILED_COLOR = "#d95926"
SURFACE = "#1a1a19"
MUTED_TEXT = "#c3c2b7"
GRID = "#383835"
# Streamlit's browser code needs a value for each side and crashes on a single number.
CHART_PADDING = {"left": 16, "right": 16, "top": 16, "bottom": 16}

SOURCE_FILTERS = {"All data": None, "Mock only": "mock", "Real only": "real"}
SOURCE_LABELS = {"mock": "MOCK", "real": "REAL", "none": "No provider"}
AUTOMATIC = "Automatic (primary provider)"


@st.cache_resource
def http_client() -> httpx.Client:
    return httpx.Client(base_url=GATEWAY_URL, timeout=CLIENT_TIMEOUT_SECONDS)


def admin_get(path: str, **params: Any) -> httpx.Response:
    headers = {"Authorization": f"Bearer {st.session_state.admin_key}"}
    return http_client().get(f"/v1/admin/{path}", headers=headers, params=params)


def load(path: str, **params: Any) -> Any:
    """Fetch admin data, or stop the page with a message the operator can act on."""
    try:
        response = admin_get(path, **params)
    except httpx.HTTPError:
        st.error("The gateway can't be reached. Check that it's running, then refresh.")
        st.stop()
    if response.status_code == 401:
        sign_out()
        st.rerun()
    if response.status_code != 200:
        st.error(f"The gateway returned status {response.status_code}. Try again.")
        st.stop()
    return response.json()


def sign_out() -> None:
    st.session_state.clear()


def show_sign_in() -> None:
    _, center, _ = st.columns([1, 1.4, 1])
    with center:
        st.title("RelayAI")
        st.caption("Sign in with the admin key to view gateway activity.")
        with st.form("sign_in"):
            key = st.text_input("Admin API key", type="password")
            submitted = st.form_submit_button("Sign in", type="primary", width="stretch")
    if not submitted:
        return
    st.session_state.admin_key = key.strip()
    try:
        status = admin_get("config").status_code
    except (httpx.HTTPError, UnicodeEncodeError):
        status = None
    if status == 200:
        st.session_state.signed_in = True
        st.rerun()
    del st.session_state.admin_key
    with center:
        if status == 401:
            st.error("That admin key isn't correct.")
        elif status == 429:
            st.error("Too many failed attempts. Wait a minute, then try again.")
        else:
            st.error("The gateway can't be reached, or the key has unsupported characters.")


def percent(value: float | None) -> str:
    return "No data" if value is None else f"{value:.1%}"


def milliseconds(value: float | None) -> str:
    return "No data" if value is None else f"{value:,.1f} ms"


def tokens(value: int | None) -> str:
    return "Not reported" if value is None else f"{value:,}"


def style(chart: alt.Chart, rows: int) -> alt.Chart:
    return (
        chart.properties(height=110 + 44 * rows, background=SURFACE, padding=CHART_PADDING)
        .configure_view(strokeWidth=0)
        .configure_axis(
            labelColor=MUTED_TEXT,
            titleColor=MUTED_TEXT,
            gridColor=GRID,
            domainColor=GRID,
            ticks=False,
            labelPadding=8,
            labelLimit=240,
        )
        .configure_legend(labelColor=MUTED_TEXT, orient="top", title=None)
    )


def count_axis() -> alt.Axis:
    return alt.Axis(tickMinStep=1, format="d")


def show_provider_chart(providers: list[dict[str, Any]]) -> None:
    rows = [
        {
            "provider": f"{row['provider']} ({SOURCE_LABELS[row['source']]})",
            "outcome": outcome,
            "requests": row[outcome.lower()],
            "order": order,
        }
        for row in providers
        for order, outcome in enumerate(("Succeeded", "Failed"))
    ]
    chart = (
        alt.Chart(alt.Data(values=rows))
        .mark_bar(size=20, stroke=SURFACE, strokeWidth=2)
        .encode(
            x=alt.X("requests:Q", title="Requests", axis=count_axis()),
            y=alt.Y("provider:N", title=None),
            color=alt.Color(
                "outcome:N",
                scale=alt.Scale(
                    domain=["Succeeded", "Failed"], range=[SUCCEEDED_COLOR, FAILED_COLOR]
                ),
            ),
            order=alt.Order("order:Q"),
            tooltip=[
                alt.Tooltip("provider:N", title="Provider"),
                alt.Tooltip("outcome:N", title="Outcome"),
                alt.Tooltip("requests:Q", title="Requests"),
            ],
        )
    )
    st.altair_chart(style(chart, len(providers)), theme=None, width="stretch")


def show_error_chart(errors: list[dict[str, Any]]) -> None:
    chart = (
        alt.Chart(alt.Data(values=errors))
        .mark_bar(size=20, color=FAILED_COLOR, cornerRadiusEnd=4)
        .encode(
            x=alt.X("total:Q", title="Requests", axis=count_axis()),
            y=alt.Y("category:N", title=None, sort="-x"),
            tooltip=[
                alt.Tooltip("category:N", title="Error"),
                alt.Tooltip("total:Q", title="Requests"),
            ],
        )
    )
    st.altair_chart(style(chart, len(errors)), theme=None, width="stretch")


def show_source_notice(metrics: dict[str, Any], source: str | None) -> None:
    sources = {row["source"] for row in metrics["providers"]}
    if source == "mock" or (source is None and sources == {"mock"}):
        st.info("**Mock data.** All provider results here are simulated. No AI model was called.")
    elif sources == {"mock", "real"}:
        st.warning(
            "**Mock and real data are combined.** Filter by source before comparing results."
        )
    elif sources == {"real"}:
        st.success("**Real data.** These provider results came from real API calls.")


def show_summary(metrics: dict[str, Any]) -> None:
    first = st.columns(4)
    first[0].metric("Total requests", f"{metrics['total']:,}", border=True)
    first[1].metric("Success rate", percent(metrics["success_rate"]), border=True)
    first[2].metric("Failure rate", percent(metrics["failure_rate"]), border=True)
    first[3].metric(
        "Average latency",
        milliseconds(metrics["avg_latency_ms"]),
        border=True,
        help="Includes retries and backoff. Excludes requests that never reached a provider.",
    )
    second = st.columns(4)
    second[0].metric("Retries", f"{metrics['retries']:,}", border=True)
    second[1].metric(
        "Failovers",
        f"{metrics['failovers']:,}",
        border=True,
        help=f"{metrics['successful_failovers']} of these requests succeeded.",
    )
    usage_help = (
        f"Reported for {metrics['requests_with_usage']} of {metrics['total']} requests. "
        "Failed attempts may have used tokens that aren't counted here."
    )
    second[2].metric("Input tokens", tokens(metrics["input_tokens"]), border=True, help=usage_help)
    second[3].metric(
        "Output tokens", tokens(metrics["output_tokens"]), border=True, help=usage_help
    )
    if metrics["rejected_by_gateway"]:
        st.caption(
            f"Failures include {metrics['rejected_by_gateway']} requests that the gateway "
            "rejected before calling a provider."
        )


def show_breakdowns(metrics: dict[str, Any]) -> None:
    left, right = st.columns(2)
    with left:
        st.subheader("Requests by final provider")
        if metrics["providers"]:
            show_provider_chart(metrics["providers"])
            st.dataframe(
                [
                    {
                        "Provider": row["provider"],
                        "Data": SOURCE_LABELS[row["source"]],
                        "Requests": row["total"],
                        "Succeeded": row["succeeded"],
                        "Failed": row["failed"],
                        "Average latency": milliseconds(row["avg_latency_ms"]),
                    }
                    for row in metrics["providers"]
                ],
                hide_index=True,
                width="stretch",
            )
            st.caption("After a failover, the request is counted under the fallback provider.")
        else:
            st.caption("No requests have reached a provider.")
    with right:
        st.subheader("Failures by type")
        if metrics["errors"]:
            show_error_chart(metrics["errors"])
        else:
            st.caption("No failures recorded.")


def show_recent_requests(source: str | None) -> None:
    st.subheader("Recent requests")
    events = load("requests", limit=50, **({"source": source} if source else {}))
    if not events:
        st.caption("No requests recorded.")
        return
    st.dataframe(
        [
            {
                "Time (UTC)": event["created_at"][:19].replace("T", " "),
                "Data": SOURCE_LABELS[event["source"]],
                "Provider": event["provider"] or "None",
                "Model": event["model"] or "None",
                "Status": event["status_code"],
                "Error": event["error_category"] or "None",
                "Latency": milliseconds(event["latency_ms"]),
                "Retries": event["retry_count"],
                "Failover from": event["failover_from"] or "None",
                "Input tokens": tokens(event["input_tokens"]),
                "Output tokens": tokens(event["output_tokens"]),
                "Request ID": event["request_id"],
            }
            for event in events
        ],
        hide_index=True,
        width="stretch",
    )


def show_health() -> None:
    st.subheader("Provider health")
    st.caption(
        "Checks run only when you ask. For real providers, the gateway requests the model "
        "list, which doesn't send a prompt. Mock results are simulated."
    )
    if st.button("Check providers"):
        st.session_state.health = load("providers/health")
    health = st.session_state.get("health", [])
    for column, result in zip(st.columns(max(len(health), 1)), health, strict=False):
        with column.container(border=True):
            st.markdown(f"**{result['provider']}** · {SOURCE_LABELS[result['source']]}")
            if result["healthy"]:
                st.markdown(":green[:material/check_circle:] Healthy")
            else:
                st.markdown(f":red[:material/error:] Unavailable: `{result['error_category']}`")
            st.caption(f"Checked in {milliseconds(result['latency_ms'])}")


def send_request() -> None:
    """Runs as a callback, so the metrics drawn afterward include this request."""
    state = st.session_state
    body: dict[str, Any] = {
        "messages": [{"role": "user", "content": state.prompt}],
        "max_tokens": state.max_tokens,
        "model": state.model,
    }
    if state.provider != AUTOMATIC:
        body["provider"] = state.provider
    try:
        response = http_client().post(
            "/v1/chat/completions",
            json=body,
            headers={"Authorization": f"Bearer {state.gateway_key.strip()}"},
        )
        state.test_result = {"status": response.status_code, "body": response.json()}
    except (httpx.HTTPError, ValueError):
        state.test_result = {"status": None, "body": {}}


def show_request_tester(config: dict[str, Any]) -> None:
    st.caption("Requests go through the gateway and are recorded. Prompts aren't stored.")
    provider = st.selectbox(
        "Provider",
        [AUTOMATIC, *config["model_allowlist"]],
        key="provider",
        help="Choosing a specific provider turns off failover for this request.",
    )
    target = config["primary_provider"] if provider == AUTOMATIC else provider
    if target not in MOCK_PROVIDERS:
        st.warning(f"This request calls **{target}** and may cost money.")

    with st.form("test_request"):
        st.selectbox("Model", config["model_allowlist"][target], key="model")
        st.text_input(
            "Gateway API key",
            type="password",
            key="gateway_key",
            help="This is different from the admin key you signed in with.",
        )
        st.text_area("Prompt", value="Explain what an API gateway does.", key="prompt")
        st.number_input("Maximum output tokens", 1, 16_000, 1_000, key="max_tokens")
        st.form_submit_button("Send request", type="primary", on_click=send_request)

    if result := st.session_state.get("test_result"):
        show_test_result(result["status"], result["body"])


def show_test_result(status: int | None, body: dict[str, Any]) -> None:
    if status is None:
        st.error("The request couldn't be completed. Check the gateway and the key you entered.")
        return
    if status != 200:
        error = body.get("error", {})
        st.error(f"{status} · {error.get('code')}: {error.get('message')}")
        st.json(body, expanded=False)
        return
    if body["simulated"]:
        st.info("**Mock response.** No AI model was called.")
    else:
        st.success(f"**Real response** from {body['provider']}.")
    # Plain text on purpose: Markdown in a model's reply could load remote images.
    st.text(body["content"] or f"No text returned (finish reason: {body['finish_reason']}).")
    details = {key: value for key, value in body.items() if key != "content"}
    st.json(details, expanded=False)


def run_scenarios() -> None:
    state = st.session_state
    selected = list(SCENARIOS) if state.scenario == "all" else [state.scenario]
    results = []
    try:
        for name in selected:
            scenario = SCENARIOS[name]
            outcome = run_scenario(http_client(), name, state.demo_key.strip())
            results.append(
                {
                    "Scenario": scenario.title,
                    "Expected": f"{scenario.expected_status} {scenario.expected_error or ''}",
                    "Actual": f"{outcome.status} {outcome.error or ''}",
                    "Retries": str(outcome.body.get("retry_count", "Not returned")),
                    "Failover": str(outcome.body.get("failover", "Not returned")),
                    "Result": "As expected" if outcome.as_expected else "Different",
                }
            )
    except (httpx.HTTPError, ValueError):
        state.scenario_error = True
    else:
        state.scenario_error = False
    state.scenario_results = results


def show_scenarios(config: dict[str, Any]) -> None:
    if not config["demo_mode"]:
        st.info("Scenarios are available only when the gateway runs in demo mode.")
        return
    st.caption("Scenarios use mock providers and go through the normal request path.")
    with st.form("scenarios"):
        st.selectbox(
            "Scenario",
            ["all", *SCENARIOS],
            key="scenario",
            format_func=lambda name: (
                "Run all scenarios"
                if name == "all"
                else f"{SCENARIOS[name].title}: {SCENARIOS[name].description}"
            ),
        )
        st.text_input("Gateway API key", type="password", key="demo_key")
        st.form_submit_button("Run", type="primary", on_click=run_scenarios)

    if st.session_state.get("scenario_error"):
        st.error("A scenario couldn't be completed. Check the gateway and the key you entered.")
    if results := st.session_state.get("scenario_results"):
        st.dataframe(results, hide_index=True, width="stretch")


def show_header(config: dict[str, Any]) -> None:
    title, actions = st.columns([5, 1], vertical_alignment="center")
    title.title("RelayAI")
    with actions.container(horizontal=True, horizontal_alignment="right"):
        st.button("Refresh", icon=":material/refresh:")
        st.button("Sign out", on_click=sign_out)

    if config["fallback_provider"] is None:
        failover = "no fallback provider"
    elif config["failover_authorized"]:
        failover = f"failover to **{config['fallback_provider']}** is authorized"
    else:
        failover = f"failover to **{config['fallback_provider']}** is **not authorized**"
    mode = " · **Demo mode**" if config["demo_mode"] else ""
    st.caption(f"Primary provider: **{config['primary_provider']}** · {failover}{mode}")


def main() -> None:
    st.set_page_config(page_title="RelayAI", page_icon=":material/hub:", layout="wide")
    if not st.session_state.get("signed_in"):
        show_sign_in()
        return

    config = load("config")
    show_header(config)
    monitor, tester, scenarios = st.tabs(["Monitoring", "Test a request", "Demo scenarios"])
    with monitor:
        choice = st.segmented_control(
            "Data source", list(SOURCE_FILTERS), default="All data", required=True
        )
        source = SOURCE_FILTERS[choice]
        metrics = load("metrics", **({"source": source} if source else {}))
        show_source_notice(metrics, source)
        show_summary(metrics)
        show_breakdowns(metrics)
        show_recent_requests(source)
        show_health()
    with tester:
        show_request_tester(config)
    with scenarios:
        show_scenarios(config)


main()
