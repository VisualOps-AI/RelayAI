import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from relayai.config import Settings
from relayai.main import create_app
from relayai.providers.base import Provider
from relayai.schemas import ProviderName

GATEWAY_KEY = "test-gateway-key-" + "g" * 24
ADMIN_KEY = "test-admin-key-" + "a" * 24
OPENAI_KEY = "test-openai-key-" + "o" * 24
ANTHROPIC_KEY = "test-anthropic-key-" + "n" * 24

CHAT_URL = "/v1/chat/completions"
CHAT_BODY = {"messages": [{"role": "user", "content": "Hello"}]}
GATEWAY_AUTH = {"Authorization": f"Bearer {GATEWAY_KEY}"}
ADMIN_AUTH = {"Authorization": f"Bearer {ADMIN_KEY}"}

MakeSettings = Callable[..., Settings]
MakeClient = Callable[..., httpx.AsyncClient]


class RecordingSleep:
    """Replaces asyncio.sleep, so backoff is checked without waiting."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.upper().startswith("RELAY_"):
            monkeypatch.delenv(name)


@pytest.fixture
def make_settings(tmp_path: Path) -> MakeSettings:
    def make(**overrides: Any) -> Settings:
        values: dict[str, Any] = {
            "gateway_api_key": GATEWAY_KEY,
            "admin_api_key": ADMIN_KEY,
            "database_path": str(tmp_path / "relayai.db"),
            "fallback_provider": "mock-backup",
            "failover_authorized": True,
            "demo_mode": True,
        }
        return Settings(_env_file=None, **(values | overrides))

    return make


@pytest.fixture
def sleep() -> RecordingSleep:
    return RecordingSleep()


@pytest.fixture
def make_client(make_settings: MakeSettings, sleep: RecordingSleep) -> MakeClient:
    def make(
        providers: dict[ProviderName, Provider] | None = None, **overrides: Any
    ) -> httpx.AsyncClient:
        app = create_app(make_settings(**overrides), providers, sleep)
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        )

    return make
