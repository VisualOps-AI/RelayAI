from collections.abc import Mapping
from dataclasses import dataclass, field

from relayai.errors import ErrorCategory
from relayai.providers.base import Provider
from relayai.providers.mock import MockProvider, MockStep
from relayai.schemas import ProviderName

SCENARIO_HEADER = "X-Relay-Scenario"
DEMO_TIMEOUT_SECONDS = 1.0


@dataclass(frozen=True)
class Scenario:
    """A repeatable demo. Scenarios script mock providers but use the normal request path."""

    title: str
    description: str
    expected_status: int
    expected_error: ErrorCategory | None = None
    scripts: Mapping[ProviderName, tuple[MockStep, ...]] = field(default_factory=dict)
    pin_primary: bool = False

    def providers(self) -> dict[ProviderName, Provider]:
        names: tuple[ProviderName, ...] = ("mock", "mock-backup")
        return {name: MockProvider(name, self.scripts.get(name, ("ok",))) for name in names}


SCENARIOS: dict[str, Scenario] = {
    "success": Scenario(
        title="Successful request",
        description="The primary mock provider answers on the first attempt.",
        expected_status=200,
    ),
    "provider_timeout": Scenario(
        title="Provider timeout",
        description="The pinned provider never answers. It may have billed the request, "
        "so the gateway doesn't retry by default.",
        expected_status=504,
        expected_error=ErrorCategory.UPSTREAM_TIMEOUT,
        scripts={"mock": ("hang",)},
        pin_primary=True,
    ),
    "temporary_outage": Scenario(
        title="Temporary outage",
        description="The pinned provider fails once, then a retry succeeds.",
        expected_status=200,
        scripts={"mock": ("outage", "ok")},
        pin_primary=True,
    ),
    "authorized_fallback": Scenario(
        title="Authorized fallback",
        description="The primary stays down and the fallback answers. "
        "This works only when failover is authorized.",
        expected_status=200,
        scripts={"mock": ("outage",)},
    ),
    "invalid_api_key": Scenario(
        title="Invalid API key",
        description="The request uses the wrong gateway key and never reaches a provider.",
        expected_status=401,
        expected_error=ErrorCategory.AUTHENTICATION_FAILED,
    ),
    "rate_limit_exceeded": Scenario(
        title="Rate limit exceeded",
        description="The request is checked by a limiter with no capacity left. "
        "Your normal quota isn't used.",
        expected_status=429,
        expected_error=ErrorCategory.RATE_LIMITED,
    ),
    "malformed_request": Scenario(
        title="Malformed request",
        description="The request body is incomplete JSON and never reaches a provider.",
        expected_status=400,
        expected_error=ErrorCategory.INVALID_REQUEST,
    ),
    "all_providers_unavailable": Scenario(
        title="All providers unavailable",
        description="The primary and the authorized fallback both stay down.",
        expected_status=503,
        expected_error=ErrorCategory.ALL_PROVIDERS_UNAVAILABLE,
        scripts={"mock": ("outage",), "mock-backup": ("outage",)},
    ),
}
