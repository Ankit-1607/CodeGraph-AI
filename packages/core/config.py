"""Application configuration loaded from environment variables / .env."""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppEnv(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class SourcePolicy(StrEnum):
    """What repository content may be sent to reasoning and embedding providers."""

    DISABLED = "DISABLED"  # no LLM calls at all
    METADATA_ONLY = "METADATA_ONLY"  # symbols, relationships, metrics; source snippets redacted
    SOURCE_ALLOWED = "SOURCE_ALLOWED"  # bounded source snippets may be sent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: AppEnv = AppEnv.DEVELOPMENT
    log_level: str = "INFO"

    database_url: str = "postgresql+psycopg://codegraph:local_dev_only@localhost:5432/codegraph"
    redis_url: str = "redis://localhost:6379/0"

    repository_root: Path = Path("./data/repositories")
    max_file_size_bytes: int = Field(default=1_048_576, gt=0)
    max_repository_files: int = Field(default=50_000, gt=0)
    max_symbol_source_chars: int = Field(default=20_000, gt=0)
    # Registering arbitrary local filesystem paths over HTTP is a dev-only convenience.
    allow_local_repository_paths: bool = False
    java_resolver_mode: Literal["auto", "lexical", "javaparser"] = "auto"
    lexical_scan_batch_files: int = Field(default=0, ge=0, le=500)
    java_resolver_jar: Path = Path("packages/resolvers/java/worker/target/codegraph-java-resolver.jar")
    java_resolver_timeout_seconds: float = Field(default=120.0, gt=0)
    java_resolver_max_files: int = Field(default=5_000, gt=0)
    java_resolver_max_source_bytes: int = Field(default=134_217_728, gt=0)

    llm_enabled: bool = False
    llm_provider: str | None = None  # "openai" | "fake"
    llm_model: str | None = None
    llm_api_key: SecretStr | None = None
    llm_base_url: str | None = None  # OpenAI-compatible endpoint override (local models)
    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    llm_max_output_tokens: int = Field(default=2000, gt=0)
    llm_max_retries: int = Field(default=2, ge=0)
    llm_source_policy: SourcePolicy = SourcePolicy.METADATA_ONLY
    llm_max_evidence_items: int = Field(default=40, gt=0)
    llm_max_snippet_lines: int = Field(default=80, gt=0)
    llm_context_budget_tokens: int = Field(default=12_000, gt=0)
    llm_log_prompts: bool = False  # debugging only; never on by default

    api_keys: str | None = None  # comma-separated; when set, X-API-Key is required on /api/v1
    llm_rate_limit_per_minute: int = Field(default=30, ge=0)  # 0 disables
    scan_executor: str = "background"  # "background" (FastAPI BackgroundTasks) | "celery"

    embeddings_enabled: bool = True
    embedding_provider: str = "hashing"  # "hashing" (local, deterministic) | "openai"
    embedding_model: str | None = None
    embedding_dimensions: int = Field(default=256, gt=0)
    embedding_batch_size: int = Field(default=64, gt=0)

    git_history_enabled: bool = True
    git_max_commits: int = Field(default=2000, gt=0)

    def safe_dict(self) -> dict[str, object]:
        """Settings suitable for logging: secrets and credentials are masked."""
        data = self.model_dump()
        data["llm_api_key"] = "***" if self.llm_api_key else None
        data["api_keys"] = "***" if self.api_keys else None
        data["database_url"] = _mask_url_credentials(self.database_url)
        data["redis_url"] = _mask_url_credentials(self.redis_url)
        return data


def _mask_url_credentials(url: str) -> str:
    scheme, sep, rest = url.partition("://")
    if not sep or "@" not in rest:
        return url
    _creds, _, host = rest.rpartition("@")
    return f"{scheme}://***@{host}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
