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
from packages.llm.providers.copilot_provider import CopilotProvider
from packages.llm.providers.factory import build_provider
from packages.llm.providers.fake import FakeLLMProvider
from packages.llm.providers.model_provider import ModelProvider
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


@pytest.mark.parametrize(("name", "url", "auth", "body", "schema_path"), [
    ("anthropic", "https://api.anthropic.com/v1/messages", "x-api-key", {
        "stop_reason": "end_turn", "content": [{"type": "text", "text": '{"summary":"ok"}'}],
    }, ("output_config", "format", "schema")),
    ("gemini", "https://generativelanguage.googleapis.com/v1beta/models/m:generateContent", "x-goog-api-key", {
        "candidates": [{"finishReason": "STOP", "content": {"parts": [
            {"thought": True, "text": "not output"}, {"text": '{"summary":"ok"}'},
        ]}}],
    }, ("generationConfig", "responseJsonSchema")),
    ("ollama", "http://127.0.0.1:11434/api/chat", None, {
        "done": True, "done_reason": "stop", "message": {"content": '{"summary":"ok"}'},
    }, ("format",)),
])
def test_native_providers_request_structured_output(name, url, auth, body, schema_path) -> None:  # noqa: ANN001
    request = _request()

    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == url
        if auth:
            assert req.headers[auth] == "test-key"
        else:
            assert "test-key" not in str(req.headers)
        payload = json.loads(req.content)
        assert '"user"' in req.content.decode() and '"sys"' in req.content.decode()
        for part in schema_path:
            payload = payload[part]
        assert payload == request.response_schema
        return httpx.Response(200, json=body)

    provider = ModelProvider(name, model="m", api_key="test-key", transport=httpx.MockTransport(handler))
    result = asyncio.run(provider.generate_structured(request))
    assert result.output == {"summary": "ok"} and result.provider == name


def test_ollama_rejects_remote_endpoint_and_truncated_output() -> None:
    with pytest.raises(LLMConfigurationError, match="loopback"):
        ModelProvider("ollama", model="m", base_url="http://example.org:11434")
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={
        "done": True, "done_reason": "length", "message": {"content": "{}"},
    }))
    with pytest.raises(LLMInvalidOutputError, match="did not complete"):
        asyncio.run(ModelProvider("ollama", model="m", transport=transport).generate_structured(_request()))


def test_copilot_bridge_sends_only_prompt_and_schema() -> None:
    request = _request()
    request.max_output_tokens = 100

    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "http://127.0.0.1:8769/generate"
        assert req.headers["authorization"] == "Bearer local-token"
        assert json.loads(req.content) == {
            "instruction": "sys", "prompt": "user", "schema": {"type": "object"}, "maxOutputTokens": 100,
        }
        return httpx.Response(200, json={"model": "mock", "text": '{"summary":"ok"}'})

    result = asyncio.run(CopilotProvider(
        api_key="local-token", timeout_seconds=1, transport=httpx.MockTransport(handler),
    ).generate_structured(request))
    assert result.output == {"summary": "ok"} and result.provider == "copilot"


def test_copilot_stale_token_and_unavailable_bridge_are_actionable() -> None:
    assert isinstance(build_provider(Settings(
        _env_file=None, llm_enabled=True, llm_provider="copilot", reasoning_api_key="local-token",
    )), CopilotProvider)
    for status, error, message in [(401, LLMAuthError, "Restart the CodeGraph"), (503, LLMProviderError, "sign-in")]:
        transport = httpx.MockTransport(lambda _, status=status: httpx.Response(status, text="sensitive payload"))
        with pytest.raises(error, match=message):
            asyncio.run(CopilotProvider(
                api_key="local-token", timeout_seconds=1, transport=transport,
            ).generate_structured(_request()))
