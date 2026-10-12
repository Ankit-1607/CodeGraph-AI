"""OpenAI Responses API adapter over httpx (no vendor SDK; also works with compatible gateways).

Structured output is requested through `text.format = json_schema` (strict). Only this module
knows the wire format; nothing here leaks into the rest of the application.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

from packages.llm.interfaces import (
    LLMAuthError,
    LLMConfigurationError,
    LLMInvalidOutputError,
    LLMProviderError,
    LLMRateLimitError,
    LLMRefusalError,
    LLMRequest,
    LLMResult,
    LLMTimeoutError,
)

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.openai.com/v1"
_RETRY_BACKOFF_SECONDS = (0.5, 1.5, 3.0)


class OpenAIProvider:
    name = "openai"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str | None = None,
        timeout_seconds: float = 60.0,
        max_retries: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise LLMConfigurationError("Set apiKeyEnv or LLM_API_KEY for the OpenAI provider.")
        if not model:
            raise LLMConfigurationError("LLM_MODEL is required for the openai provider")
        self.model = model
        self._base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        self._transport = transport

    def _payload(self, request: LLMRequest) -> dict[str, Any]:
        return {
            "model": self.model,
            "input": [
                {"role": "developer", "content": request.system_instruction},
                {"role": "user", "content": request.user_prompt},
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": request.response_schema_name,
                    "schema": request.response_schema,
                    "strict": True,
                }
            },
            "max_output_tokens": request.max_output_tokens,
            "store": False,
            "metadata": {"task_type": request.task_type.value, "prompt_version": request.prompt_version},
        }

    async def generate_structured(self, request: LLMRequest) -> LLMResult:
        return await post_structured(
            f"{self._base_url}/responses", self._headers, self._payload(request), lambda body: _parse(body, self.model),
            timeout=self._timeout, retries=self._max_retries, transport=self._transport,
        )


async def post_structured(
    url: str, headers: dict[str, str], payload: dict[str, Any], parse: Callable[[dict[str, Any]], LLMResult],
    *, timeout: float, retries: int, transport: httpx.AsyncBaseTransport | None = None, trust_env: bool = True,
) -> LLMResult:
    started = time.perf_counter()
    async with httpx.AsyncClient(timeout=timeout, transport=transport, trust_env=trust_env) as client:
        for attempt in range(retries + 1):
            try:
                response = await client.post(url, headers=headers, json=payload)
            except httpx.TimeoutException:
                error: Exception = LLMTimeoutError("provider request timed out")
            except httpx.HTTPError as exc:
                error = LLMProviderError(f"provider transport error: {type(exc).__name__}")
            else:
                error = _classify_status(response)
                if error is None:
                    try:
                        body = response.json()
                        if not isinstance(body, dict):
                            raise TypeError
                        result = parse(body)
                    except (ValueError, TypeError, AttributeError, KeyError, IndexError) as exc:
                        raise LLMInvalidOutputError("provider returned an invalid structured response") from exc
                    result.latency_ms = int((time.perf_counter() - started) * 1000)
                    result.retries = attempt
                    return result
            if not getattr(error, "retryable", False) or attempt == retries:
                raise error
            delay = _RETRY_BACKOFF_SECONDS[min(attempt, len(_RETRY_BACKOFF_SECONDS) - 1)]
            logger.warning("llm.retry", extra={"attempt": attempt + 1, "code": getattr(error, "code", "")})
            await asyncio.sleep(delay)
    raise LLMConfigurationError("provider retry count must be non-negative")


def _classify_status(response: httpx.Response):  # noqa: ANN202
    status = response.status_code
    if status < 300:
        return None
    if status in (401, 403):
        return LLMAuthError("provider rejected credentials")
    if status == 429:
        return LLMRateLimitError("provider rate limit")
    if status in (400, 404, 422):
        return LLMInvalidOutputError(f"provider rejected the request (HTTP {status}); check model and endpoint")
    if status >= 500:
        return LLMProviderError(f"provider error {status}")
    return LLMProviderError(f"unexpected provider status {status}")


def _parse(body: dict[str, Any], model: str) -> LLMResult:
    text_parts: list[str] = []
    for item in body.get("output", []):
        if item.get("type") != "message":
            continue
        for content in item.get("content", []):
            if content.get("type") == "refusal":
                raise LLMRefusalError("provider refused the request")
            if content.get("type") == "output_text":
                text_parts.append(content.get("text", ""))
    if body.get("status") == "incomplete":
        raise LLMInvalidOutputError("provider did not complete the response")
    output = parse_json_object("".join(text_parts))
    usage = body.get("usage") or {}
    return LLMResult(
        output=output,
        provider="openai",
        model=body.get("model") or model,
        input_tokens=usage.get("input_tokens"),
        output_tokens=usage.get("output_tokens"),
        provider_request_id=body.get("id"),
    )


def parse_json_object(text: str) -> dict[str, Any]:
    raw = text.strip()
    if not raw:
        raise LLMInvalidOutputError("provider returned no text output")
    try:
        output = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMInvalidOutputError("provider output is not valid JSON") from exc
    if not isinstance(output, dict):
        raise LLMInvalidOutputError("provider output is not a JSON object")
    return output
