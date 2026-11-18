from __future__ import annotations

from typing import TypedDict

from packages.core.config import Settings, SourcePolicy
from packages.llm.interfaces import LLMConfigurationError, LLMDisabledError, LLMProvider
from packages.llm.providers.copilot_provider import CopilotProvider
from packages.llm.providers.fake import FakeLLMProvider
from packages.llm.providers.model_provider import ModelProvider
from packages.llm.providers.openai_provider import OpenAIProvider


class _ProviderOptions(TypedDict):
    api_key: str
    model: str
    base_url: str | None
    timeout_seconds: float
    max_retries: int


def build_provider(settings: Settings) -> LLMProvider:
    if not settings.llm_enabled or settings.llm_source_policy is SourcePolicy.DISABLED:
        raise LLMDisabledError("LLM features are disabled (LLM_ENABLED=false or policy DISABLED)")
    name = (settings.llm_provider or "").lower()
    if name == "fake":
        return FakeLLMProvider(model=settings.llm_model or "fake-model")
    key = settings.reasoning_api_key
    if key is None and name == "openai":
        key = settings.llm_api_key
    options: _ProviderOptions = {
        "api_key": key.get_secret_value() if key is not None else "",
        "model": settings.llm_model or "",
        "base_url": settings.llm_base_url,
        "timeout_seconds": settings.llm_timeout_seconds,
        "max_retries": settings.llm_max_retries,
    }
    if name == "openai":
        return OpenAIProvider(**options)
    if name in ("anthropic", "gemini", "ollama"):
        return ModelProvider(name, **options)
    if name == "copilot":
        return CopilotProvider(
            api_key=options["api_key"], base_url=settings.llm_base_url, timeout_seconds=settings.llm_timeout_seconds,
        )
    raise LLMConfigurationError("Unknown reasoning provider; check the server configuration.")
