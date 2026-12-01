from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

ProviderName = Literal["mock", "mock-backup", "openai", "anthropic"]
DataSource = Literal["mock", "real", "none"]
FinishReason = Literal["stop", "length", "content_filter", "other"]

MOCK_PROVIDERS: frozenset[str] = frozenset({"mock", "mock-backup"})

MessageText = Annotated[str, StringConstraints(max_length=20_000, pattern=r"\S")]


def data_source(provider: str | None) -> DataSource:
    if provider is None:
        return "none"
    return "mock" if provider in MOCK_PROVIDERS else "real"


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: MessageText


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[Message] = Field(min_length=1, max_length=50)
    max_tokens: int = Field(default=4096, ge=1, le=16_000, strict=True)
    provider: ProviderName | None = Field(
        default=None, description="Pins one allowlisted provider and disables failover."
    )
    model: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="Must be allowlisted for the selected provider.",
    )

    @model_validator(mode="after")
    def check_message_order(self) -> Self:
        if any(message.role == "system" for message in self.messages[1:]):
            raise ValueError("only the first message may use the system role")
        if self.messages[-1].role != "user":
            raise ValueError("the last message must use the user role")
        return self


class Usage(BaseModel):
    input_tokens: int | None = None
    output_tokens: int | None = None


class ProviderResult(BaseModel):
    content: str
    finish_reason: FinishReason
    usage: Usage | None = Field(
        default=None, description="Null when the provider did not report token usage."
    )


class ChatResponse(ProviderResult):
    request_id: str
    provider: ProviderName
    model: str
    simulated: bool = Field(description="True when a mock provider produced the content.")
    retry_count: int
    failover: bool
    latency_ms: float
