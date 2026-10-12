from pathlib import Path

import pytest

from packages.core.config import AppEnv, Settings, SourcePolicy, _mask_url_credentials, get_settings
from packages.core.exceptions import ConfigurationError


def test_defaults_have_llm_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_ENV", raising=False)
    settings = Settings(_env_file=None)
    assert settings.llm_enabled is False
    assert settings.llm_api_key is None
    assert settings.app_env is AppEnv.DEVELOPMENT


def test_environment_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MAX_FILE_SIZE_BYTES", "2048")
    monkeypatch.setenv("LLM_API_KEY", "super-secret")
    settings = Settings(_env_file=None)
    assert settings.app_env is AppEnv.PRODUCTION
    assert settings.max_file_size_bytes == 2048
    assert settings.llm_api_key is not None
    assert settings.llm_api_key.get_secret_value() == "super-secret"


def test_safe_dict_masks_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "super-secret")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://user:pw@db:5432/codegraph")
    safe = Settings(_env_file=None).safe_dict()
    assert safe["llm_api_key"] == "***"
    assert safe["database_url"] == "postgresql+psycopg://***@db:5432/codegraph"
    assert "super-secret" not in repr(safe)
    assert "pw@" not in repr(safe)


def test_mask_url_without_credentials_is_unchanged() -> None:
    assert _mask_url_credentials("redis://localhost:6379/0") == "redis://localhost:6379/0"


def test_limits_must_be_positive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_REPOSITORY_FILES", "0")
    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_java_resolver_mode_is_validated() -> None:
    settings = Settings(_env_file=None, java_resolver_mode="javaparser")
    assert settings.java_resolver_mode == "javaparser"
    with pytest.raises(ValueError):
        Settings(_env_file=None, java_resolver_mode="guess")


@pytest.fixture
def reasoning_xml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CODEGRAPH_REASONING_CONFIG", raising=False)
    get_settings.cache_clear()
    yield tmp_path / "reasoning.local.xml"
    get_settings.cache_clear()


def test_reasoning_xml_replaces_provider_settings_but_not_embedding_key(
    reasoning_xml: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_SOURCE_POLICY", "SOURCE_ALLOWED")
    monkeypatch.setenv("LLM_API_KEY", "legacy-embedding-key")
    monkeypatch.setenv("LLM_BASE_URL", "https://stale.example")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    Path(".env").write_text("ANTHROPIC_API_KEY=fixture-key\n", encoding="utf-8")
    reasoning_xml.write_text(
        '<reasoning enabled="true" provider="anthropic" model="m" apiKeyEnv="ANTHROPIC_API_KEY"/>', encoding="utf-8"
    )
    settings = get_settings()
    assert settings.llm_enabled and settings.llm_provider == "anthropic"
    assert not settings.llm_base_url and settings.llm_source_policy is SourcePolicy.METADATA_ONLY
    assert settings.reasoning_api_key and settings.reasoning_api_key.get_secret_value() == "fixture-key"
    assert settings.llm_api_key and settings.llm_api_key.get_secret_value() == "legacy-embedding-key"
    assert "fixture-key" not in repr(settings.safe_dict())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "process-key")
    assert get_settings() is settings
    get_settings.cache_clear()
    key = get_settings().reasoning_api_key
    assert key and key.get_secret_value() == "process-key"


@pytest.mark.parametrize("text", [
    '<reasoning apiKey="secret-text" />',
    '<reasoning enabled="secret-text" />',
    '<!DOCTYPE reasoning [<!ENTITY key "secret-text">]><reasoning model="&key;" />',
])
def test_reasoning_xml_rejects_unsafe_or_invalid_settings(reasoning_xml: Path, text: str) -> None:
    reasoning_xml.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigurationError) as error:
        get_settings()
    assert "secret-text" not in str(error.value)
