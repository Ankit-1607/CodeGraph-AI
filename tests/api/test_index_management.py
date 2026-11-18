from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from packages.core.config import get_settings
from packages.storage.models.core import EdgeRow, RevisionRow
from packages.storage.models.llm import LLMRequestLogRow
from packages.storage.repositories.core import AnalysisRunStore

BASE = "/api/v1/repositories"


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("ALLOW_LOCAL_REPOSITORY_PATHS", "true")
    monkeypatch.setenv("GIT_HISTORY_ENABLED", "false")
    get_settings.cache_clear()
    for directory, filename, content in (
        ("service", "Api.java", "package service; public class Api { public void ping() {} }"),
        ("caller", "Caller.java",
         "package caller; import service.Api; public class Caller { void call(Api api) { api.ping(); } }"),
        ("other", "Keep.java", "package other; public class Keep {}"),
    ):
        (tmp_path / directory).mkdir()
        (tmp_path / directory / filename).write_text(content, encoding="utf-8")
    return tmp_path


def register(client: TestClient, path: Path, folders: tuple[str, ...] = ()) -> str:
    response = client.post(BASE, json={"local_path": str(path), "folders": list(folders)})
    assert response.status_code == 201, response.text
    return f"{BASE}/{response.json()['repository_id']}"


def run_scan(client: TestClient, repo: str, selection: dict[str, list[str]] | None = None) -> dict:
    response = client.post(f"{repo}/scans", json=selection)
    assert response.status_code == 202, response.text
    return client.get(f"/api/v1/analysis-runs/{response.json()['analysis_run_id']}").json()


def caller_dependencies(client: TestClient, repo: str, revision_id: str) -> dict:
    query = {"revision_id": revision_id}
    matches = client.get(f"{repo}/symbols", params={**query, "q": "Caller.call("}).json()["items"]
    assert len(matches) == 1
    return client.get(f"{repo}/symbols/{matches[0]['symbol_id']}/dependencies", params=query).json()


@pytest.mark.parametrize("batch_size", (0, 1))
def test_partial_refresh_rechecks_unchanged_callers_and_ignores_unselected_disk_edits(
    client: TestClient, checkout: Path, monkeypatch: pytest.MonkeyPatch, batch_size: int,
) -> None:
    monkeypatch.setenv("LEXICAL_SCAN_BATCH_FILES", str(batch_size))
    get_settings.cache_clear()
    repo = register(client, checkout)
    initial = run_scan(client, repo)
    assert initial["status"] == "SUCCEEDED", initial
    assert initial["stats"].get("lexical_scan_batch_files", 0) == batch_size
    original = initial["revision_id"]
    assert any(item["target"]["qualified_name"] == "service.Api.ping()"
               for item in caller_dependencies(client, repo, original)["callees"])

    (checkout / "service" / "Api.java").write_text(
        "package service; public class Api { public void pong() {} }", encoding="utf-8",
    )
    (checkout / "caller" / "Caller.java").write_text(
        "package caller; import service.Api; public class Caller { void call(Api api) { api.pong(); } }",
        encoding="utf-8",
    )
    (checkout / "other").rename(checkout / "moved")
    partial = run_scan(client, repo, {"files": ["service/Api.java"]})
    assert partial["status"] == "SUCCEEDED", partial
    assert partial["stats"]["partial_refresh"] == {"files_read_from_disk": 1, "files_retained": 2}
    deps = caller_dependencies(client, repo, partial["revision_id"])
    assert not deps["callees"] and deps["unresolved_reference_count"] > 0
    assert client.get(f"{repo}/symbols", params={"q": "other.Keep"}).json()["items"]
    assert caller_dependencies(client, repo, original)["callees"]

    folders = run_scan(client, repo, {"folders": ["caller", "other"]})
    assert folders["status"] == "SUCCEEDED", folders
    assert folders["stats"]["incremental"]["removed"] == 1
    assert not client.get(f"{repo}/symbols", params={"q": "other.Keep"}).json()["items"]
    assert any(item["target"]["qualified_name"] == "service.Api.pong()" and item["site_start_line"] == 1
               for item in caller_dependencies(client, repo, folders["revision_id"])["callees"])


def test_partial_refresh_rejects_escaping_or_out_of_scope_paths_and_retains_active_snapshot(
    client: TestClient, checkout: Path,
) -> None:
    repo = register(client, checkout, ("service",))
    initial = run_scan(client, repo)
    assert initial["status"] == "SUCCEEDED", initial
    for path in ("../outside.java", "other/Keep.java", "service/DoesNotExist.java"):
        failed = run_scan(client, repo, {"files": [path]})
        assert failed["status"] == "FAILED" and failed["stage"] == "DISCOVERY"
        assert client.get(repo).json()["active_revision_id"] == initial["revision_id"]


def test_delete_index_blocks_pending_scan_and_removes_only_selected_data(
    client: TestClient, checkout: Path, session_factory: sessionmaker[Session],
) -> None:
    removed = register(client, checkout)
    retained = register(client, checkout, ("service",))
    target_id = UUID(removed.rsplit("/", 1)[-1])
    run = run_scan(client, removed)
    other = run_scan(client, retained)
    assert run["status"] == other["status"] == "SUCCEEDED"
    with session_factory.begin() as session:
        pending = AnalysisRunStore(session).create(target_id).id
        session.add(LLMRequestLogRow(
            repository_id=target_id, revision_id=UUID(run["revision_id"]), answer_id=pending,
            task_type="dependency_explanation", provider="fake", status="SUCCEEDED",
        ))
    assert client.delete(removed).status_code == 400
    with session_factory.begin() as session:
        store = AnalysisRunStore(session)
        claimed = store.claim(pending)
        assert claimed is not None
        store.fail(claimed, "test", "test finished")
    deleted = client.delete(removed)
    assert deleted.status_code == 204, deleted.text
    assert client.get(removed).status_code == 404
    assert client.get(f"/api/v1/analysis-runs/{run['analysis_run_id']}").status_code == 404
    assert client.get(retained).json()["active_revision_id"] == other["revision_id"]
    assert (checkout / "service" / "Api.java").is_file()
    with session_factory() as session:
        assert session.get(RevisionRow, UUID(run["revision_id"])) is None
        assert session.scalar(select(func.count()).select_from(EdgeRow).where(
            EdgeRow.revision_id == UUID(run["revision_id"]),
        )) == 0
        assert session.scalar(select(func.count()).select_from(LLMRequestLogRow).where(
            LLMRequestLogRow.repository_id == target_id,
        )) == 0
