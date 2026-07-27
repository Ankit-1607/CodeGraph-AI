import pytest

from packages.core.config import AppEnv, Settings, _mask_url_credentials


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
