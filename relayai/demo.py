"""Run the demo scenarios against a running gateway: python -m relayai.demo"""

import os
import sys
from dataclasses import dataclass
from typing import Any

import httpx

from relayai.config import Settings
from relayai.scenarios import SCENARIO_HEADER, SCENARIOS

DEFAULT_GATEWAY_URL = "http://127.0.0.1:8000"
# Longer than the gateway can spend on retries and backoff in a scenario.
CLIENT_TIMEOUT_SECONDS = 120.0


@dataclass(frozen=True)
class ScenarioOutcome:
    status: int
    error: str | None
    body: dict[str, Any]
    as_expected: bool


def run_scenario(client: httpx.Client, name: str, gateway_key: str) -> ScenarioOutcome:
    scenario = SCENARIOS[name]
    headers = {"Authorization": f"Bearer {gateway_key}", SCENARIO_HEADER: name}
    payload: dict[str, Any] = {"messages": [{"role": "user", "content": "Demo request"}]}
    if scenario.pin_primary:
        payload["provider"] = "mock"

    if name == "invalid_api_key":
        headers["Authorization"] = "Bearer wrong-key"
    if name == "malformed_request":
        response = client.post("/v1/chat/completions", headers=headers, content=b'{"messages": [')
    else:
        response = client.post("/v1/chat/completions", headers=headers, json=payload)

    body = response.json()
    error = body.get("error", {}).get("code")
    return ScenarioOutcome(
        status=response.status_code,
        error=error,
        body=body,
        as_expected=(response.status_code, error)
        == (scenario.expected_status, scenario.expected_error),
    )


def main() -> int:
    gateway_key = Settings().gateway_api_key.get_secret_value()
    url = os.environ.get("RELAY_GATEWAY_URL", DEFAULT_GATEWAY_URL)
    unexpected = 0
    with httpx.Client(base_url=url, timeout=CLIENT_TIMEOUT_SECONDS) as client:
        for name in SCENARIOS:
            outcome = run_scenario(client, name, gateway_key)
            unexpected += not outcome.as_expected
            print(
                f"{'OK ' if outcome.as_expected else 'BAD'} {name:<26} {outcome.status} "
                f"{outcome.error or '-':<26} retries={outcome.body.get('retry_count', '-')} "
                f"failover={outcome.body.get('failover', '-')}"
            )
    return 1 if unexpected else 0


if __name__ == "__main__":
    sys.exit(main())
