import pytest

from relayai.config import Settings
from relayai.errors import ErrorCategory, GatewayError, ProviderError
from relayai.providers.base import Provider
from relayai.providers.mock import MockProvider
from relayai.router import Router, RouteTrace
from relayai.schemas import ChatRequest, ProviderResult
from tests.conftest import MakeSettings, RecordingSleep

pytestmark = pytest.mark.anyio

C = ErrorCategory


class ScriptedProvider:
    """Raises each error in turn, then succeeds."""

    def __init__(self, *errors: ProviderError) -> None:
        self._errors = list(errors)
        self.models: list[str] = []

    @property
    def calls(self) -> int:
        return len(self.models)

    async def complete(self, request: ChatRequest, model: str) -> ProviderResult:
        self.models.append(model)
        if self._errors:
            raise self._errors.pop(0)
        return ProviderResult(content="ok", finish_reason="stop")

    async def check_health(self) -> None:
        return None


def failing(category: ErrorCategory) -> ScriptedProvider:
    return ScriptedProvider(*(ProviderError(category) for _ in range(20)))


def chat(**fields: object) -> ChatRequest:
    return ChatRequest.model_validate({"messages": [{"role": "user", "content": "Hi"}], **fields})


def build(
    settings: Settings,
    primary: Provider,
    backup: Provider,
    sleep: RecordingSleep,
    timeout: float | None = None,
) -> Router:
    return Router(
        settings, {"mock": primary, "mock-backup": backup}, timeout_seconds=timeout, sleep=sleep
    )


async def test_uses_the_configured_primary(
    make_settings: MakeSettings, sleep: RecordingSleep
) -> None:
    primary, backup, trace = ScriptedProvider(), ScriptedProvider(), RouteTrace()
    await build(make_settings(), primary, backup, sleep).route(chat(), trace)
    assert (primary.calls, backup.calls) == (1, 0)
    assert trace == RouteTrace(provider="mock", model="mock-standard")


async def test_primary_provider_is_configurable(
    make_settings: MakeSettings, sleep: RecordingSleep
) -> None:
    settings = make_settings(
        primary_provider="mock-backup", fallback_provider="mock", demo_mode=False
    )
    mock, backup = ScriptedProvider(), ScriptedProvider()
    await build(settings, mock, backup, sleep).route(chat(), RouteTrace())
    assert (mock.calls, backup.calls) == (0, 1)


@pytest.mark.parametrize(
    ("fields", "category"),
    [
        ({"provider": "openai"}, C.PROVIDER_NOT_ALLOWED),
        ({"model": "other-model"}, C.MODEL_NOT_ALLOWED),
    ],
)
async def test_allowlists_are_enforced_before_any_call(
    make_settings: MakeSettings,
    sleep: RecordingSleep,
    fields: dict[str, str],
    category: ErrorCategory,
) -> None:
    primary, backup = ScriptedProvider(), ScriptedProvider()
    with pytest.raises(GatewayError) as caught:
        await build(make_settings(), primary, backup, sleep).route(chat(**fields), RouteTrace())
    assert (caught.value.status_code, caught.value.category) == (403, category)
    assert (primary.calls, backup.calls) == (0, 0)


@pytest.mark.parametrize(
    "category", [C.UPSTREAM_UNAVAILABLE, C.UPSTREAM_CONNECTION_FAILED, C.UPSTREAM_RATE_LIMITED]
)
async def test_transient_failures_are_retried(
    make_settings: MakeSettings, sleep: RecordingSleep, category: ErrorCategory
) -> None:
    primary, backup = ScriptedProvider(ProviderError(category)), ScriptedProvider()
    trace = RouteTrace()
    await build(make_settings(), primary, backup, sleep).route(chat(), trace)
    assert (primary.calls, backup.calls, trace.retry_count) == (2, 0, 1)


async def test_retries_are_bounded_and_backoff_grows(
    make_settings: MakeSettings, sleep: RecordingSleep
) -> None:
    settings = make_settings(max_retries=4, backoff_base_seconds=1, backoff_max_seconds=4)
    primary, trace = failing(C.UPSTREAM_UNAVAILABLE), RouteTrace()
    router = build(settings, primary, ScriptedProvider(), sleep)
    with pytest.raises(ProviderError):
        await router.route(chat(provider="mock"), trace)
    assert (primary.calls, trace.retry_count) == (5, 4)
    for delay, ceiling in zip(sleep.delays, [1, 2, 4, 4], strict=True):
        assert ceiling / 2 <= delay <= ceiling


@pytest.mark.parametrize(
    "category",
    [C.UPSTREAM_AUTH_FAILED, C.UPSTREAM_REJECTED_REQUEST, C.UPSTREAM_BAD_RESPONSE],
)
async def test_permanent_failures_never_retry_or_fail_over(
    make_settings: MakeSettings, sleep: RecordingSleep, category: ErrorCategory
) -> None:
    primary, backup = failing(category), ScriptedProvider()
    with pytest.raises(ProviderError) as caught:
        await build(make_settings(), primary, backup, sleep).route(chat(), RouteTrace())
    assert caught.value.category is category
    assert (primary.calls, backup.calls) == (1, 0)


async def test_retry_after_sets_the_minimum_delay(
    make_settings: MakeSettings, sleep: RecordingSleep
) -> None:
    primary = ScriptedProvider(ProviderError(C.UPSTREAM_RATE_LIMITED, retry_after=5))
    await build(make_settings(), primary, ScriptedProvider(), sleep).route(chat(), RouteTrace())
    assert sleep.delays == [5]


async def test_long_retry_after_skips_retries_and_fails_over(
    make_settings: MakeSettings, sleep: RecordingSleep
) -> None:
    primary = ScriptedProvider(ProviderError(C.UPSTREAM_RATE_LIMITED, retry_after=600))
    backup = ScriptedProvider()
    await build(make_settings(), primary, backup, sleep).route(chat(), RouteTrace())
    assert (primary.calls, backup.calls, sleep.delays) == (1, 1, [])


async def test_hanging_provider_times_out_without_a_retry(
    make_settings: MakeSettings, sleep: RecordingSleep
) -> None:
    primary = MockProvider("mock", ("hang",))
    router = build(make_settings(), primary, ScriptedProvider(), sleep, timeout=0.01)
    with pytest.raises(ProviderError) as caught:
        await router.route(chat(provider="mock"), RouteTrace())
    assert caught.value.category is C.UPSTREAM_TIMEOUT
    assert primary.calls == 1


async def test_ambiguous_failures_are_retried_only_when_enabled(
    make_settings: MakeSettings, sleep: RecordingSleep
) -> None:
    settings = make_settings(retry_ambiguous_failures=True)
    primary, trace = MockProvider("mock", ("hang", "ok")), RouteTrace()
    await build(settings, primary, ScriptedProvider(), sleep, timeout=0.01).route(chat(), trace)
    assert (primary.calls, trace.retry_count) == (2, 1)


@pytest.mark.parametrize(
    ("category", "primary_calls"),
    [(C.UPSTREAM_UNAVAILABLE, 3), (C.UPSTREAM_TIMEOUT, 1), (C.UPSTREAM_CONNECTION_LOST, 1)],
)
async def test_authorized_failover_uses_the_fallback_model(
    make_settings: MakeSettings,
    sleep: RecordingSleep,
    category: ErrorCategory,
    primary_calls: int,
) -> None:
    settings = make_settings(
        model_allowlist={"mock": ["model-a"], "mock-backup": ["model-b", "model-c"]}
    )
    primary, backup, trace = failing(category), ScriptedProvider(), RouteTrace()
    await build(settings, primary, backup, sleep).route(chat(model="model-a"), trace)
    assert (primary.calls, backup.models) == (primary_calls, ["model-b"])
    assert (trace.provider, trace.model, trace.failover_from) == ("mock-backup", "model-b", "mock")


async def test_fallback_is_never_called_without_authorization(
    make_settings: MakeSettings, sleep: RecordingSleep
) -> None:
    primary, backup = failing(C.UPSTREAM_UNAVAILABLE), ScriptedProvider()
    router = build(make_settings(failover_authorized=False), primary, backup, sleep)
    with pytest.raises(ProviderError) as caught:
        await router.route(chat(), RouteTrace())
    assert caught.value.category is C.UPSTREAM_UNAVAILABLE
    assert backup.calls == 0


async def test_pinned_provider_never_fails_over(
    make_settings: MakeSettings, sleep: RecordingSleep
) -> None:
    primary, backup = failing(C.UPSTREAM_UNAVAILABLE), ScriptedProvider()
    router = build(make_settings(), primary, backup, sleep)
    with pytest.raises(ProviderError):
        await router.route(chat(provider="mock"), RouteTrace())
    assert backup.calls == 0


async def test_failure_of_both_providers_is_reported(
    make_settings: MakeSettings, sleep: RecordingSleep
) -> None:
    primary, backup = failing(C.UPSTREAM_UNAVAILABLE), failing(C.UPSTREAM_UNAVAILABLE)
    trace = RouteTrace()
    with pytest.raises(ProviderError) as caught:
        await build(make_settings(), primary, backup, sleep).route(chat(), trace)
    assert caught.value.category is C.ALL_PROVIDERS_UNAVAILABLE
    assert (primary.calls, backup.calls, trace.retry_count) == (3, 3, 4)
