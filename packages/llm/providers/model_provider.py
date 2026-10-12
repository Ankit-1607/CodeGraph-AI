"""Native structured-output requests for Anthropic, Gemini and Ollama."""

from __future__ import annotations

import re
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from packages.llm.interfaces import LLMConfigurationError, LLMInvalidOutputError, LLMRefusalError, LLMRequest, LLMResult
from packages.llm.providers.openai_provider import parse_json_object, post_structured

ModelProviderName = Literal["anthropic", "gemini", "ollama"]


def _portable_schema(schema: dict[str, Any]) -> dict[str, Any]:
    # These constraints aren't portable; the original response model still enforces them.
    unsupported = {"minLength", "maxLength", "minItems", "maxItems"}
    reduced = {key: value for key, value in schema.items() if key not in unsupported}
    for key in ("properties", "$defs"):
        if key in reduced:
            reduced[key] = {name: _portable_schema(node) for name, node in reduced[key].items()}
    if "items" in reduced:
        reduced["items"] = _portable_schema(reduced["items"])
    if "anyOf" in reduced:
        reduced["anyOf"] = [_portable_schema(node) for node in reduced["anyOf"]]
    return reduced


def loopback_url(value: str) -> str:
    try:
        url = urlsplit(value)
        valid = (
            url.scheme == "http" and url.hostname in {"127.0.0.1", "::1"}
            and url.port not in (None, 0) and url.path in ("", "/")
            and not (url.username is not None or url.query or url.fragment)
        )
    except ValueError:
        valid = False
    if not valid:
        raise LLMConfigurationError("Use an HTTP loopback base URL with an explicit port and no path or credentials.")
    return value.rstrip("/")


class ModelProvider:
    def __init__(
        self, name: ModelProviderName, *, model: str, api_key: str = "", base_url: str | None = None,
        timeout_seconds: float = 60.0, max_retries: int = 2, transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not model or (name == "gemini" and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", model)):
            raise LLMConfigurationError(f"Set a valid model ID for the {name} provider.")
        if name != "ollama" and (base_url or not api_key):
            raise LLMConfigurationError(f"The {name} provider requires an API key and uses its official endpoint.")
        self.name = name
        self.model = model
        self._timeout = timeout_seconds
        self._retries = max_retries
        self._transport = transport
        if name == "anthropic":
            self._url = "https://api.anthropic.com/v1/messages"
            self._headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
        elif name == "gemini":
            self._url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            self._headers = {"x-goog-api-key": api_key}
        else:
            self._url = loopback_url(base_url or "http://127.0.0.1:11434") + "/api/chat"
            self._headers = {}

    async def generate_structured(self, request: LLMRequest) -> LLMResult:
        schema = request.response_schema
        if self.name == "anthropic":
            payload = {
                "model": self.model, "max_tokens": request.max_output_tokens, "system": request.system_instruction,
                "messages": [{"role": "user", "content": request.user_prompt}],
                "output_config": {"format": {"type": "json_schema", "schema": _portable_schema(schema)}},
            }
        elif self.name == "gemini":
            payload = {
                "systemInstruction": {"parts": [{"text": request.system_instruction}]},
                "contents": [{"role": "user", "parts": [{"text": request.user_prompt}]}],
                "generationConfig": {
                    "maxOutputTokens": request.max_output_tokens, "responseMimeType": "application/json",
                    "responseJsonSchema": _portable_schema(schema),
                },
            }
        else:
            payload = {
                "model": self.model, "stream": False, "format": schema,
                "options": {"num_predict": request.max_output_tokens},
                "messages": [
                    {"role": "system", "content": request.system_instruction},
                    {"role": "user", "content": request.user_prompt},
                ],
            }
        return await post_structured(
            self._url, self._headers, payload, self._parse, timeout=self._timeout, retries=self._retries,
            transport=self._transport, trust_env=self.name != "ollama",
        )

    def _parse(self, body: dict[str, Any]) -> LLMResult:
        if self.name == "anthropic":
            stop = body.get("stop_reason")
            if stop == "refusal":
                raise LLMRefusalError("provider refused the request")
            if stop != "end_turn":
                raise LLMInvalidOutputError("provider did not complete the response")
            text = "".join(part["text"] for part in body["content"] if part.get("type") == "text")
            usage = body.get("usage", {})
            model = body.get("model")
            input_tokens, output_tokens = usage.get("input_tokens"), usage.get("output_tokens")
            request_id = body.get("id")
        elif self.name == "gemini":
            if body.get("promptFeedback", {}).get("blockReason"):
                raise LLMRefusalError("provider refused the request")
            candidate = body["candidates"][0]
            if candidate.get("finishReason") in {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}:
                raise LLMRefusalError("provider refused the request")
            if candidate.get("finishReason") != "STOP":
                raise LLMInvalidOutputError("provider did not complete the response")
            text = "".join(part.get("text", "") for part in candidate["content"]["parts"] if not part.get("thought"))
            usage = body.get("usageMetadata", {})
            model, input_tokens, output_tokens = (
                body.get("modelVersion"), usage.get("promptTokenCount"), usage.get("candidatesTokenCount"),
            )
            request_id = body.get("responseId")
        else:
            if body.get("done") is not True or body.get("done_reason") == "length":
                raise LLMInvalidOutputError("provider did not complete the response")
            text = body["message"]["content"]
            model = body.get("model")
            input_tokens, output_tokens = body.get("prompt_eval_count"), body.get("eval_count")
            request_id = None
        return LLMResult(
            output=parse_json_object(text), provider=self.name, model=model or self.model,
            input_tokens=input_tokens, output_tokens=output_tokens, provider_request_id=request_id,
        )
