"""Shared fixtures: isolated settings, in-memory SQLite database, scanned fixture repository,
and an API client bound to the test database."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from apps.api.dependencies import get_db_session
from apps.api.main import create_app
from packages.core.config import Settings, get_settings
from packages.ingestion.pipeline import ScanSummary, scan_local_repository
from packages.storage.database import make_engine, make_session_factory
from packages.storage.models import Base

FIXTURE_REPO = Path(__file__).parent / "fixtures" / "fixture-java-project"


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Tests never read a developer's real .env or inherit LLM/database credentials."""
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("LLM_ENABLED", "false")
    monkeypatch.setenv("JAVA_RESOLVER_MODE", "lexical")
    monkeypatch.setenv("LEXICAL_SCAN_BATCH_FILES", "0")
    monkeypatch.setenv("DATABASE_URL", "sqlite+pysqlite:///:memory:")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def test_settings() -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        database_url="sqlite+pysqlite:///:memory:",
        java_resolver_mode="lexical",
    )


@pytest.fixture
def session_factory(test_settings: Settings) -> Iterator[sessionmaker[Session]]:
    engine = make_engine(test_settings.database_url)
    Base.metadata.create_all(engine)
    yield make_session_factory(engine)
    engine.dispose()


@pytest.fixture
def scanned_fixture(session_factory: sessionmaker[Session], test_settings: Settings) -> ScanSummary:
    summary = scan_local_repository(FIXTURE_REPO, session_factory=session_factory, settings=test_settings)
    assert summary.status == "SUCCEEDED", summary.error
    return summary


@pytest.fixture
def client(session_factory: sessionmaker[Session]) -> Iterator[TestClient]:
    app = create_app()

    def _override() -> Iterator[Session]:
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db_session] = _override
    with TestClient(app) as test_client:
        yield test_client
