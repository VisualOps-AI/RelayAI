import json
import logging
import sys
from typing import Any

import pytest
from pydantic import ValidationError

from relayai.logs import JsonFormatter, redact
from relayai.security import RateLimiter
from tests.conftest import ADMIN_KEY, GATEWAY_KEY, OPENAI_KEY, MakeClient, MakeSettings

REAL_OPENAI = {
    "demo_mode": False,
    "failover_authorized": False,
    "fallback_provider": None,
    "primary_provider": "openai",
    "model_allowlist": {"openai": ["model-x"]},
}


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer TOPSECRET",
        "{'authorization': 'Bearer TOPSECRET'}",
        "x-api-key: TOPSECRET",
        '{"api_key": "TOPSECRET"}',
        "password=TOPSECRET",
        '{"password": "two words TOPSECRET"}',
        "the key is sk-ant-TOPSECRET-123",
        "contact TOPSECRET@example.com",
    ],
)
def test_sensitive_text_is_redacted(text: str) -> None:
    assert "TOPSECRET" not in redact(text)


def test_configured_secrets_are_redacted_without_a_known_pattern() -> None:
    assert redact("value: hunter2-value", ["hunter2-value"]) == "value: [REDACTED]"


def test_ordinary_text_is_unchanged() -> None:
    text = "provider attempt failed after 2 retries"
    assert redact(text) == text


def test_log_lines_are_json_and_leave_out_exception_messages() -> None:
    try:
        raise ValueError("PRIVATE-PROMPT")
    except ValueError:
        record = logging.LogRecord(
            "test", logging.ERROR, __file__, 1, "failed for %s", (GATEWAY_KEY,), sys.exc_info()
        )
    record.event = {"request_id": "abc", "note": ADMIN_KEY, "attempt": 2}

    line = JsonFormatter([GATEWAY_KEY, ADMIN_KEY]).format(record)
    entry = json.loads(line)

    assert (entry["exception"], entry["request_id"], entry["attempt"]) == ("ValueError", "abc", 2)
    assert entry["trace"]
    for secret in (GATEWAY_KEY, ADMIN_KEY, "PRIVATE-PROMPT"):
        assert secret not in line


@pytest.mark.anyio
async def test_requests_never_log_prompts_or_keys(
    make_client: MakeClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    headers = {"Authorization": f"Bearer {GATEWAY_KEY}"}
    bodies: list[dict[str, Any]] = [
        {"messages": [{"role": "user", "content": "PRIVATE-PROMPT"}]},
        {"messages": [{"role": "PRIVATE-PROMPT", "content": "PRIVATE-PROMPT"}]},
    ]
    async with make_client() as client:
        for body in bodies:
            await client.post("/v1/chat/completions", json=body, headers=headers)

    output = "\n".join(JsonFormatter().format(record) for record in caplog.records)
    assert "request completed" in output
    assert "PRIVATE-PROMPT" not in output
    assert GATEWAY_KEY not in output


def test_rate_limiter_uses_a_sliding_window_for_each_key() -> None:
    now = 0.0
    limiter = RateLimiter(2, 10, clock=lambda: now)
    assert limiter.check("a") is None
    now = 4.0
    assert limiter.check("a") is None
    assert limiter.check("a") == 6
    assert limiter.check("b") is None
    now = 10.0
    assert limiter.check("a") is None
    assert limiter.check("a") == 4


def test_rate_limiter_with_no_capacity_always_rejects() -> None:
    assert RateLimiter(0, 60).check("a") == 60


def test_retry_after_is_not_rounded_up_by_floating_point_error() -> None:
    """At this clock value, adding and then subtracting the time gives slightly over 60."""
    now = 4.001
    assert now + 60 - now > 60
    assert RateLimiter(0, 60, clock=lambda: now).check("a") == 60


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"gateway_api_key": "short"}, "at least 32"),
        ({"admin_api_key": GATEWAY_KEY}, "must all be different"),
        ({**REAL_OPENAI}, "API key is not set"),
        ({**REAL_OPENAI, "openai_api_key": GATEWAY_KEY}, "must all be different"),
        ({"model_allowlist": {"mock-backup": ["m"]}}, "primary provider is not in the allowlist"),
        ({"model_allowlist": {"mock": ["m"]}}, "fallback provider is not in the allowlist"),
        ({"model_allowlist": {"mock": []}}, "at least one model"),
        ({"fallback_provider": "mock"}, "must be different"),
        ({"fallback_provider": None}, "no fallback provider is set"),
        (
            {
                **REAL_OPENAI,
                "openai_api_key": OPENAI_KEY,
                "fallback_provider": "mock",
                "model_allowlist": {"openai": ["model-x"], "mock": ["mock-standard"]},
            },
            "between mock and real",
        ),
        (
            {
                "openai_api_key": OPENAI_KEY,
                "model_allowlist": {"mock": ["m"], "mock-backup": ["m"], "openai": ["model-x"]},
            },
            "only mock providers",
        ),
        (
            {"primary_provider": "mock-backup", "fallback_provider": "mock"},
            "requires mock as the primary",
        ),
    ],
)
def test_unsafe_settings_are_rejected_without_showing_secrets(
    make_settings: MakeSettings, overrides: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message) as caught:
        make_settings(**overrides)
    for secret in (GATEWAY_KEY, ADMIN_KEY, OPENAI_KEY):
        assert secret not in str(caught.value)


def test_unprefixed_provider_keys_are_ignored(
    make_settings: MakeSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI_KEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", OPENAI_KEY)
    settings = make_settings()
    assert settings.openai_api_key is None
    assert settings.anthropic_api_key is None
