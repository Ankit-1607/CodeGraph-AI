"""Provider-neutral contracts. No vendor SDK types may appear here."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel, Field

from packages.core.exceptions import CodeGraphError


class TaskType(StrEnum):
    DEPENDENCY_EXPLANATION = "DEPENDENCY_EXPLANATION"
    SYMBOL_EXPLANATION = "SYMBOL_EXPLANATION"
    CODE_DISCOVERY = "CODE_DISCOVERY"
    INVESTIGATION = "INVESTIGATION"
    ARCHITECTURE_EXPLANATION = "ARCHITECTURE_EXPLANATION"
    IMPACT_EXPLANATION = "IMPACT_EXPLANATION"
    CODE_REVIEW = "CODE_REVIEW"
    GIT_EXPLANATION = "GIT_EXPLANATION"
    DETERMINISTIC_LOOKUP = "DETERMINISTIC_LOOKUP"
    UNSUPPORTED_OR_NEEDS_CLARIFICATION = "UNSUPPORTED_OR_NEEDS_CLARIFICATION"


class LLMRequest(BaseModel):
    task_type: TaskType
    prompt_version: str
    system_instruction: str
    user_prompt: str
    evidence_packet: dict[str, Any]
    response_schema_name: str
    response_schema: dict[str, Any]
    max_output_tokens: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class LLMResult(BaseModel):
    output: dict[str, Any]
    provider: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: int | None = None
    provider_request_id: str | None = None
    retries: int = 0


class LLMProvider(Protocol):
    name: str

    async def generate_structured(self, request: LLMRequest) -> LLMResult: ...


# -- errors ------------------------------------------------------------------------------------


class LLMError(CodeGraphError):
    code = "LLM_ERROR"
    retryable = False


class LLMDisabledError(LLMError):
    code = "LLM_DISABLED"


class LLMConfigurationError(LLMError):
    code = "LLM_CONFIGURATION_ERROR"


class LLMAuthError(LLMError):
    code = "LLM_AUTH_ERROR"


class LLMRateLimitError(LLMError):
    code = "LLM_RATE_LIMITED"
    retryable = True


class LLMTimeoutError(LLMError):
    code = "LLM_TIMEOUT"
    retryable = True


class LLMProviderError(LLMError):
    code = "LLM_PROVIDER_ERROR"
    retryable = True


class LLMInvalidOutputError(LLMError):
    code = "LLM_INVALID_OUTPUT"


class LLMRefusalError(LLMError):
    code = "LLM_REFUSED"
