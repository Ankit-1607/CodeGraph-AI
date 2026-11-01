"""Client for the authenticated, local VS Code Copilot bridge."""

from __future__ import annotations

from typing import Any

import httpx

from packages.llm.interfaces import LLMAuthError, LLMConfigurationError, LLMProviderError, LLMRequest, LLMResult
from packages.llm.providers.model_provider import loopback_url
from packages.llm.providers.openai_provider import parse_json_object, post_structured


class CopilotProvider:
    name = "copilot"

    def __init__(
        self, *, api_key: str, timeout_seconds: float, base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise LLMConfigurationError("Use CodeGraph AI: Open with Copilot in VS Code to start a managed session.")
        self._url = loopback_url(base_url or "http://127.0.0.1:8769") + "/generate"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._timeout = timeout_seconds
        self._transport = transport

    async def generate_structured(self, request: LLMRequest) -> LLMResult:
        payload = {
            "instruction": request.system_instruction,
            "prompt": request.user_prompt,
            "schema": request.response_schema,
            "maxOutputTokens": request.max_output_tokens,
        }
        try:
            return await post_structured(
                self._url, self._headers, payload, self._parse,
                timeout=self._timeout, retries=0, transport=self._transport, trust_env=False,
            )
        except LLMAuthError:
            raise LLMAuthError(
                "The VS Code bridge token no longer matches. Restart the CodeGraph Copilot session in VS Code."
            ) from None
        except LLMProviderError:
            raise LLMProviderError(
                "Copilot is unavailable. Check the bridge, model access and sign-in in VS Code."
            ) from None

    @staticmethod
    def _parse(body: dict[str, Any]) -> LLMResult:
        return LLMResult(output=parse_json_object(body["text"]), provider="copilot", model=body["model"])
