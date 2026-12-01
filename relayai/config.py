from itertools import combinations
from typing import Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from relayai.schemas import MOCK_PROVIDERS, ProviderName, data_source


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="RELAY_",
        env_file=".env",
        env_ignore_empty=True,
        extra="ignore",
        # Validation errors are printed at startup and would otherwise include secrets.
        hide_input_in_errors=True,
    )

    gateway_api_key: SecretStr = Field(min_length=32)
    admin_api_key: SecretStr = Field(min_length=32)
    # Prefixed on purpose: an OPENAI_API_KEY or ANTHROPIC_API_KEY that happens to be
    # exported in the shell must never enable a paid provider.
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None

    model_allowlist: dict[ProviderName, list[str]] = {
        "mock": ["mock-standard"],
        "mock-backup": ["mock-standard"],
    }
    primary_provider: ProviderName = "mock"
    fallback_provider: ProviderName | None = None
    failover_authorized: bool = False

    request_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    max_retries: int = Field(default=2, ge=0, le=5)
    retry_ambiguous_failures: bool = False
    backoff_base_seconds: float = Field(default=0.5, ge=0, le=10)
    backoff_max_seconds: float = Field(default=8.0, ge=0, le=60)

    rate_limit_requests: int = Field(default=30, ge=1)
    rate_limit_window_seconds: float = Field(default=60.0, gt=0)
    auth_failure_limit: int = Field(default=20, ge=1)
    max_body_bytes: int = Field(default=262_144, ge=1_024)

    demo_mode: bool = False
    database_path: str = "data/relayai.db"
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65_535)
    allowed_hosts: list[str] = ["localhost", "127.0.0.1"]

    @field_validator("model_allowlist")
    @classmethod
    def check_allowlist(
        cls, allowlist: dict[ProviderName, list[str]]
    ) -> dict[ProviderName, list[str]]:
        if any(not models or not all(models) for models in allowlist.values()):
            raise ValueError("every allowlisted provider needs at least one model name")
        return allowlist

    @model_validator(mode="after")
    def check_credentials(self) -> Self:
        for provider in self.model_allowlist:
            if provider not in MOCK_PROVIDERS and not self.upstream_key(provider):
                raise ValueError(f"{provider} is allowlisted but its API key is not set")
        if any(first == second for first, second in combinations(self.secret_values(), 2)):
            raise ValueError("gateway, admin, and provider API keys must all be different")
        return self

    @model_validator(mode="after")
    def check_routing(self) -> Self:
        if self.primary_provider not in self.model_allowlist:
            raise ValueError("the primary provider is not in the allowlist")
        if self.fallback_provider:
            if self.fallback_provider not in self.model_allowlist:
                raise ValueError("the fallback provider is not in the allowlist")
            if self.fallback_provider == self.primary_provider:
                raise ValueError("the primary and fallback providers must be different")
            if data_source(self.fallback_provider) != data_source(self.primary_provider):
                raise ValueError("failover between mock and real providers is not allowed")
        elif self.failover_authorized:
            raise ValueError("failover is authorized but no fallback provider is set")
        if self.demo_mode and self.primary_provider != "mock":
            raise ValueError("demo mode requires mock as the primary provider")
        if self.demo_mode and any(p not in MOCK_PROVIDERS for p in self.model_allowlist):
            raise ValueError("demo mode requires an allowlist with only mock providers")
        return self

    def upstream_key(self, provider: ProviderName) -> str:
        keys = {"openai": self.openai_api_key, "anthropic": self.anthropic_api_key}
        key = keys.get(provider)
        return key.get_secret_value() if key else ""

    def secret_values(self) -> list[str]:
        secrets = (
            self.gateway_api_key,
            self.admin_api_key,
            self.openai_api_key,
            self.anthropic_api_key,
        )
        return [secret.get_secret_value() for secret in secrets if secret]

    @property
    def authorized_fallback(self) -> ProviderName | None:
        return self.fallback_provider if self.failover_authorized else None
