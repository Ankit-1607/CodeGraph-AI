from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from packages.core.config import Settings
from packages.llm.interfaces import (
    LLMAuthError,
    LLMConfigurationError,
    LLMDisabledError,
    LLMInvalidOutputError,
    LLMProviderError,
    LLMRateLimitError,
    LLMRefusalError,
    LLMRequest,
    LLMTimeoutError,
    TaskType,
)
from packages.llm.providers.factory import build_provider
from packages.llm.providers.fake import FakeLLMProvider
from packages.llm.providers.openai_provider import OpenAIProvider


def _request() -> LLMRequest:
    return LLMRequest(
        task_type=TaskType.DEPENDENCY_EXPLANATION,
        prompt_version="v1",
        system_instruction="sys",
        user_prompt="user",
        evidence_packet={"evidence": []},
        response_schema_name="X",
        response_schema={"type": "object"},
    )


def _provider(handler, retries: int = 0) -> OpenAIProvider:  # noqa: ANN001
    return OpenAIProvider(
        api_key="k", model="m", transport=httpx.MockTransport(handler), max_retries=retries, timeout_seconds=1
    )


def _ok_body(text: str) -> dict:
    return {
        "id": "resp_1",
        "model": "m-2026",
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


def test_openai_structured_success_and_payload_shape() -> None:
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["payload"] = json.loads(req.content)
        seen["auth"] = req.headers["authorization"]
        return httpx.Response(200, json=_ok_body(json.dumps({"summary": "ok"})))

    result = asyncio.run(_provider(handler).generate_structured(_request()))
    assert result.output == {"summary": "ok"} and result.model == "m-2026"
    assert result.input_tokens == 10 and result.provider_request_id == "resp_1"
    assert seen["auth"] == "Bearer k"
    assert (
        seen["payload"]["text"]["format"]["type"] == "json_schema"
        and seen["payload"]["text"]["format"]["strict"] is True
    )
    assert seen["payload"]["store"] is False
    assert [m["role"] for m in seen["payload"]["input"]] == ["developer", "user"]


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, LLMAuthError),
        (403, LLMAuthError),
        (429, LLMRateLimitError),
        (400, LLMInvalidOutputError),
        (500, LLMProviderError),
    ],
)
def test_openai_status_mapping(status: int, error: type) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"message": "boom"}})

    with pytest.raises(error):
        asyncio.run(_provider(handler).generate_structured(_request()))


def test_openai_retries_transient_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr("packages.llm.providers.openai_provider.asyncio.sleep", no_sleep)

    def handler(_: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503)
        return httpx.Response(200, json=_ok_body("{}"))

    result = asyncio.run(_provider(handler, retries=2).generate_structured(_request()))
    assert calls["n"] == 3 and result.retries == 2


def test_openai_does_not_retry_auth_errors() -> None:
    calls = {"n": 0}

    def handler(_: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(401)

    with pytest.raises(LLMAuthError):
        asyncio.run(_provider(handler, retries=3).generate_structured(_request()))
    assert calls["n"] == 1


def test_openai_timeout_malformed_and_refusal() -> None:
    def timeout(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(LLMTimeoutError):
        asyncio.run(_provider(timeout).generate_structured(_request()))

    def malformed(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_ok_body("not json"))

    with pytest.raises(LLMInvalidOutputError):
        asyncio.run(_provider(malformed).generate_structured(_request()))

    def refusal(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"output": [{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}]}
        )

    with pytest.raises(LLMRefusalError):
        asyncio.run(_provider(refusal).generate_structured(_request()))

    def empty(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"output": []})

    with pytest.raises(LLMInvalidOutputError):
        asyncio.run(_provider(empty).generate_structured(_request()))


def test_factory_respects_disabled_and_unknown() -> None:
    with pytest.raises(LLMDisabledError):
        build_provider(Settings(_env_file=None, llm_enabled=False))
    with pytest.raises(LLMDisabledError):
        build_provider(Settings(_env_file=None, llm_enabled=True, llm_provider="fake", llm_source_policy="DISABLED"))
    with pytest.raises(LLMConfigurationError):
        build_provider(Settings(_env_file=None, llm_enabled=True, llm_provider="nope"))
    with pytest.raises(LLMConfigurationError):
        build_provider(Settings(_env_file=None, llm_enabled=True, llm_provider="openai", llm_model="m"))  # no key
    assert isinstance(build_provider(Settings(_env_file=None, llm_enabled=True, llm_provider="fake")), FakeLLMProvider)


def test_fake_provider_scripting() -> None:
    provider = FakeLLMProvider(scripted=[{"a": 1}, LLMRateLimitError("x")])
    assert asyncio.run(provider.generate_structured(_request())).output == {"a": 1}
    with pytest.raises(LLMRateLimitError):
        asyncio.run(provider.generate_structured(_request()))
