from typing import Any

import httpx

from relayai.providers.http import HttpProvider
from relayai.schemas import ChatRequest, FinishReason, ProviderResult, Usage

FINISH_REASONS: dict[str, FinishReason] = {
    "stop": "stop",
    "length": "length",
    "content_filter": "content_filter",
}


class OpenAIProvider(HttpProvider):
    base_url = "https://api.openai.com"
    completion_path = "/v1/chat/completions"

    def __init__(self, client: httpx.AsyncClient, api_key: str) -> None:
        super().__init__(client, {"Authorization": f"Bearer {api_key}"})

    def build_payload(self, request: ChatRequest, model: str) -> dict[str, Any]:
        return {
            "model": model,
            "messages": [message.model_dump() for message in request.messages],
            "max_completion_tokens": request.max_tokens,
        }

    def parse(self, data: dict[str, Any]) -> ProviderResult:
        choice = data["choices"][0]
        message = choice["message"]
        refusal = message.get("refusal")
        usage = data.get("usage")
        return ProviderResult(
            content=refusal or message.get("content") or "",
            finish_reason="content_filter"
            if refusal
            else FINISH_REASONS.get(choice.get("finish_reason"), "other"),
            usage=Usage(
                input_tokens=usage.get("prompt_tokens"),
                output_tokens=usage.get("completion_tokens"),
            )
            if usage
            else None,
        )
