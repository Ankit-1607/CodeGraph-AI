from __future__ import annotations

from packages.core.config import Settings, SourcePolicy
from packages.llm.interfaces import LLMConfigurationError, LLMDisabledError, LLMProvider
from packages.llm.providers.fake import FakeLLMProvider
from packages.llm.providers.openai_provider import OpenAIProvider


def build_provider(settings: Settings) -> LLMProvider:
    if not settings.llm_enabled or settings.llm_source_policy is SourcePolicy.DISABLED:
        raise LLMDisabledError("LLM features are disabled (LLM_ENABLED=false or policy DISABLED)")
    name = (settings.llm_provider or "").lower()
    if name == "fake":
        return FakeLLMProvider(model=settings.llm_model or "fake-model")
    if name == "openai":
        return OpenAIProvider(
            api_key=settings.llm_api_key.get_secret_value() if settings.llm_api_key else "",
            model=settings.llm_model or "",
            base_url=settings.llm_base_url,
            timeout_seconds=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )
    raise LLMConfigurationError(f"unknown LLM provider {settings.llm_provider!r}")
