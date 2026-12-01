from typing import Protocol

from relayai.schemas import ChatRequest, ProviderResult


class Provider(Protocol):
    async def complete(self, request: ChatRequest, model: str) -> ProviderResult:
        """Return a normalized result, or raise ProviderError."""
        ...

    async def check_health(self) -> None:
        """Raise ProviderError if the provider is unusable. Must not generate tokens."""
        ...
