"""Git intelligence tests build a throwaway Git repository from the fixture project."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from packages.core.config import Settings
from packages.git_intelligence import history_for_path, hotspots, parse_git_log
from packages.ingestion.pipeline import scan_local_repository
from packages.llm.interfaces import TaskType
from packages.llm.orchestration.query_service import QueryService
from packages.llm.providers.fake import FakeLLMProvider
from packages.storage.repositories.core import RevisionStore, SymbolStore
from tests.conftest import FIXTURE_REPO

LEGACY = "src/main/java/com/example/report/LegacyReportService.java"


def _git(root: Path, *args: str) -> None:
    env = {
        "GIT_AUTHOR_NAME": "Dev One",
        "GIT_AUTHOR_EMAIL": "dev1@example.com",
        "GIT_COMMITTER_NAME": "Dev One",
        "GIT_COMMITTER_EMAIL": "dev1@example.com",
        "PATH": __import__("os").environ["PATH"],
    }
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=env)


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, root)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "initial import")
    legacy = root / LEGACY
    for i in range(3):
        legacy.write_text(legacy.read_text() + f"\n// change {i}\n")
        _git(root, "add", ".")
        _git(root, "commit", "-q", "-m", f"tweak report {i}")
    order = root / "src/main/java/com/example/model/Order.java"
    order.write_text(order.read_text() + "\n// touch\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "touch order model")
    return root


def test_parse_git_log_handles_numstat_and_renames() -> None:
    raw = (
        "\x1eabc\x1f\x1fAnn\x1fann@x.io\x1f2026-01-02T03:04:05+00:00\x1fadd files\n"
        "10\t0\tsrc/A.java\n3\t1\tsrc/{old => new}/B.java\n-\t-\tbin/blob\n"
        "\x1edef\x1fabc\x1fBob\x1fbob@x.io\x1f2026-01-03T03:04:05+00:00\x1fsecond\n1\t1\tsrc/A.java\n"
    )
    commits = parse_git_log(raw)
    assert [c.sha for c in commits] == ["abc", "def"]
    assert commits[0].changes[0] == ("src/A.java", None, "MODIFIED", 10, 0)
    assert commits[0].changes[1] == ("src/new/B.java", "src/old/B.java", "RENAMED", 3, 1)
    assert commits[0].changes[2][3:] == (0, 0)
    assert commits[1].parents == ["abc"]


def test_scan_indexes_git_history_and_hotspots(
    git_repo: Path, session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    summary = scan_local_repository(git_repo, session_factory=session_factory, settings=test_settings)
    assert summary.status == "SUCCEEDED" and summary.commit_sha and len(summary.commit_sha) == 40
    assert summary.stats["git_commits_indexed"] == 5
    with session_factory() as s:
        spots = hotspots(s, summary.repository_id, revision_id=summary.revision_id, limit=5)
        assert spots[0].path == LEGACY and spots[0].change_count == 4
        assert spots[0].complexity_findings >= 1 and spots[0].score > spots[0].change_count
        assert spots[0].authors == 1 and spots[0].churn > 0
        history = history_for_path(s, summary.repository_id, LEGACY)
        assert len(history) == 4 and history[0][0].message_subject == "tweak report 2"
        assert history[0][0].author_email_hash and "@" not in history[0][0].author_email_hash
    # Re-scan is idempotent on commits.
    second = scan_local_repository(git_repo, session_factory=session_factory, settings=test_settings)
    assert second.stats["git_commits_indexed"] == 0 and second.stats["git_commits_total"] == 5


@pytest.mark.parametrize("allow_source", [False, True])
def test_git_endpoints_and_explanation(
    git_repo: Path,
    client: TestClient,
    session_factory: sessionmaker[Session],
    test_settings: Settings,
    allow_source: bool,
) -> None:
    summary = scan_local_repository(git_repo, session_factory=session_factory, settings=test_settings)
    repo = summary.repository_id
    spots = client.get(f"/api/v1/repositories/{repo}/git-hotspots", params={"limit": 3}).json()
    assert spots["items"][0]["path"] == LEGACY and "score" in spots["definitions"]
    hist = client.get(f"/api/v1/repositories/{repo}/git-history", params={"path": LEGACY}).json()
    assert len(hist["commits"]) == 4

    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url="sqlite+pysqlite:///:memory:",
        llm_enabled=True,
        llm_provider="fake",
        llm_source_policy="SOURCE_ALLOWED" if allow_source else "METADATA_ONLY",
    )
    with session_factory() as s:
        rev = RevisionStore(s).get(summary.revision_id)
        target = SymbolStore(s).find_by_qualified_name(rev.id, "com.example.report.LegacyReportService")[0]
        svc = QueryService(s, settings, FakeLLMProvider())
        answer = asyncio.run(
            svc.answer_question(repo, "What changed recently around this class?", target_symbol_id=target.symbol_id)
        )
    assert answer.task_type is TaskType.GIT_EXPLANATION and answer.status == "COMPLETED"
    changes = [e for e in answer.packet.evidence if e.type.value == "GIT_CHANGE"]
    commits = [e for e in changes if "subject" in e.data]
    if allow_source:
        assert any(e.data["subject"] == "tweak report 2" for e in commits)
        assert all(e.untrusted_content for e in commits)
    else:
        assert commits and all(e.redacted and e.data["subject"] == "[REDACTED BY POLICY]" for e in commits)
        assert "tweak report 2" not in str(answer.packet.for_model())
    assert any("hotspot" in (e.data.get("summary") or "") for e in changes)


def test_non_git_repository_degrades_gracefully(
    tmp_path: Path, session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    local_root = tmp_path / "non-git"
    shutil.copytree(FIXTURE_REPO, local_root, ignore=shutil.ignore_patterns("target"))
    scan = scan_local_repository(local_root, session_factory=session_factory, settings=test_settings)
    assert scan.commit_sha is None
    assert scan.stats.get("git_available") is False or scan.stats.get("git_commits_indexed", 0) == 0
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url="sqlite+pysqlite:///:memory:",
        llm_enabled=True,
        llm_provider="fake",
    )
    with session_factory() as s:
        svc = QueryService(s, settings, FakeLLMProvider())
        answer = asyncio.run(svc.answer_question(scan.repository_id, "Which files changed most recently?"))
    assert answer.task_type is TaskType.GIT_EXPLANATION
    assert answer.status == "INSUFFICIENT_EVIDENCE"
    assert any("No Git history" in lim for lim in answer.packet.limitations)
