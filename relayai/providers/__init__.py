import httpx

from relayai.config import Settings
from relayai.providers.anthropic import AnthropicProvider
from relayai.providers.base import Provider
from relayai.providers.mock import MockProvider
from relayai.providers.openai import OpenAIProvider
from relayai.schemas import ProviderName


def build_providers(settings: Settings, client: httpx.AsyncClient) -> dict[ProviderName, Provider]:
    """Build allowlisted providers only, so no other provider can be called."""
    return {name: _build(name, settings, client) for name in settings.model_allowlist}


def _build(name: ProviderName, settings: Settings, client: httpx.AsyncClient) -> Provider:
    match name:
        case "openai":
            return OpenAIProvider(client, settings.upstream_key(name))
        case "anthropic":
            return AnthropicProvider(client, settings.upstream_key(name))
        case "mock" | "mock-backup":
            return MockProvider(name)
