import asyncio
import hashlib
from collections.abc import Sequence
from typing import Literal

from relayai.errors import ErrorCategory, ProviderError
from relayai.schemas import ChatRequest, ProviderName, ProviderResult

MockStep = Literal["ok", "outage", "hang"]


class MockProvider:
    """Deterministic provider. Each call uses the next scripted step; the last one repeats."""

    def __init__(self, name: ProviderName, script: Sequence[MockStep] = ("ok",)) -> None:
        self._name = name
        self._script = script
        self.calls = 0

    async def complete(self, request: ChatRequest, model: str) -> ProviderResult:
        step = self._script[min(self.calls, len(self._script) - 1)]
        self.calls += 1
        if step == "outage":
            raise ProviderError(ErrorCategory.UPSTREAM_UNAVAILABLE, upstream_status=503)
        if step == "hang":
            await asyncio.Event().wait()

        conversation = "\n".join(f"{m.role}:{m.content}" for m in request.messages)
        digest = hashlib.sha256(f"{model}\n{conversation}".encode()).hexdigest()[:12]
        # No model ran, so there is no token usage to report.
        return ProviderResult(
            content=f"Simulated response from {self._name} ({model}). Input fingerprint: {digest}",
            finish_reason="stop",
        )

    async def check_health(self) -> None:
        return None
