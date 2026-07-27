"""OpenAI Responses API adapter over httpx (no vendor SDK; also works with compatible gateways).

Structured output is requested through `text.format = json_schema` (strict). Only this module
knows the wire format; nothing here leaks into the rest of the application.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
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
            raise LLMConfigurationError("LLM_API_KEY is required for the openai provider")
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
        payload = self._payload(request)
        started = time.perf_counter()
        attempt = 0
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            while True:
                try:
                    response = await client.post(f"{self._base_url}/responses", headers=self._headers, json=payload)
                except httpx.TimeoutException as exc:
                    error: Exception = LLMTimeoutError("provider request timed out")
                    error.__cause__ = exc
                except httpx.HTTPError as exc:
                    error = LLMProviderError(f"provider transport error: {type(exc).__name__}")
                    error.__cause__ = exc
                else:
                    error = _classify_status(response)
                    if error is None:
                        result = _parse(response.json(), self.model)
                        result.latency_ms = int((time.perf_counter() - started) * 1000)
                        result.retries = attempt
                        return result
                if not getattr(error, "retryable", False) or attempt >= self._max_retries:
                    raise error
                delay = _RETRY_BACKOFF_SECONDS[min(attempt, len(_RETRY_BACKOFF_SECONDS) - 1)]
                logger.warning("llm.retry", extra={"attempt": attempt + 1, "code": getattr(error, "code", "")})
                await asyncio.sleep(delay)
                attempt += 1


def _classify_status(response: httpx.Response):  # noqa: ANN202
    status = response.status_code
    if status < 300:
        return None
    detail = _safe_error_message(response)
    if status in (401, 403):
        return LLMAuthError("provider rejected credentials")
    if status == 429:
        return LLMRateLimitError("provider rate limit")
    if status in (400, 404, 422):
        return LLMInvalidOutputError(f"provider rejected request: {detail}")
    if status >= 500:
        return LLMProviderError(f"provider error {status}")
    return LLMProviderError(f"unexpected provider status {status}")


def _safe_error_message(response: httpx.Response) -> str:
    try:
        return str(response.json().get("error", {}).get("message", ""))[:300]
    except (ValueError, AttributeError):
        return ""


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
        raise LLMInvalidOutputError(
            f"incomplete response: {body.get('incomplete_details', {}).get('reason', 'unknown')}"
        )
    raw = "".join(text_parts).strip()
    if not raw:
        raise LLMInvalidOutputError("provider returned no text output")
    try:
        output = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMInvalidOutputError("provider output is not valid JSON") from exc
    if not isinstance(output, dict):
        raise LLMInvalidOutputError("provider output is not a JSON object")
    usage = body.get("usage") or {}
    return LLMResult(
        output=output,
        provider="openai",
        model=body.get("model") or model,
        input_tokens=usage.get("input_tokens"),
        output_tokens=usage.get("output_tokens"),
        provider_request_id=body.get("id"),
    )
