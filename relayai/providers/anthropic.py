from typing import Any

import httpx

from relayai.providers.http import HttpProvider
from relayai.schemas import ChatRequest, FinishReason, ProviderResult, Usage

API_VERSION = "2026-10-21"

# A refusal is a completed response (HTTP 200). It is never retried or sent to a fallback.
FINISH_REASONS: dict[str, FinishReason] = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
    "refusal": "content_filter",
}


class AnthropicProvider(HttpProvider):
    base_url = "https://api.anthropic.com"
    completion_path = "/v1/messages"

    def __init__(self, client: httpx.AsyncClient, api_key: str) -> None:
        super().__init__(client, {"x-api-key": api_key, "anthropic-version": API_VERSION})

    def build_payload(self, request: ChatRequest, model: str) -> dict[str, Any]:
        """Move the system message, which the schema allows only first, to its own field."""
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": request.max_tokens,
            "messages": [m.model_dump() for m in request.messages if m.role != "system"],
        }
        if request.messages[0].role == "system":
            payload["system"] = request.messages[0].content
        return payload

    def parse(self, data: dict[str, Any]) -> ProviderResult:
        usage = data.get("usage")
        return ProviderResult(
            content="".join(block["text"] for block in data["content"] if block["type"] == "text"),
            finish_reason=FINISH_REASONS.get(str(data.get("stop_reason")), "other"),
            usage=Usage(
                input_tokens=usage.get("input_tokens"),
                output_tokens=usage.get("output_tokens"),
            )
            if usage
            else None,
        )
