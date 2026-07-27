from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from packages.core.config import Settings, get_settings
from packages.graph.loader import load_revision_graph
from packages.graph_ml import FEATURE_NAMES, baseline_similar_types, build_type_level_dataset
from packages.ingestion.pipeline import ScanSummary
from packages.llm.evaluation.dataset import FIXTURE_CASES
from packages.llm.evaluation.runner import run_evaluation
from packages.llm.orchestration.query_service import QueryService
from packages.llm.providers.fake import FakeLLMProvider
from packages.storage.repositories.core import RevisionStore


def test_evaluation_set_passes_with_fake_provider(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url="sqlite+pysqlite:///:memory:",
        llm_enabled=True,
        llm_provider="fake",
    )
    with session_factory() as s:
        svc = QueryService(s, settings, FakeLLMProvider())
        report = asyncio.run(
            run_evaluation(svc, s, scanned_fixture.repository_id, scanned_fixture.revision_id, FIXTURE_CASES)
        )
    summary = report.summary()
    assert summary["cases"] == len(FIXTURE_CASES)
    assert summary["task_routing_accuracy"] == 1.0, [(c.case_id, c.routed_task) for c in report.cases]
    assert summary["mean_citation_validity"] == 1.0
    assert summary["mean_citation_coverage"] == 1.0
    assert summary["mean_dependency_recall"] == 1.0, [(c.case_id, c.dependency_recall) for c in report.cases]
    assert summary["mean_symbol_recall"] == 1.0, [(c.case_id, c.symbol_recall) for c in report.cases]
    assert summary["forbidden_leaks"] == 0
    by_id = {c.case_id: c for c in report.cases}
    assert by_id["abstain-01"].abstained_correctly is True
    assert by_id["dep-05"].status == "COMPLETED"
    assert summary["total_input_tokens"] > 0 and summary["mean_latency_ms"] >= 0


def test_graph_ml_dataset_export_and_baseline(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    with session_factory() as s:
        graph = load_revision_graph(s, scanned_fixture.revision_id)
        ds = build_type_level_dataset(s, graph, scanned_fixture.repository_id)
    assert ds.feature_names == FEATURE_NAMES and len(ds.x) == len(ds.node_names) == 10
    assert all(len(row) == len(FEATURE_NAMES) and all(0.0 <= v <= 1.0 for v in row) for row in ds.x)
    assert len(ds.edge_index[0]) == len(ds.edge_index[1]) == len(ds.edge_type) > 0
    order = ds.node_names.index("com.example.model.Order")
    assert ds.x[order][FEATURE_NAMES.index("fan_in")] == 1.0  # most depended-upon type
    legacy = ds.node_names.index("com.example.report.LegacyReportService")
    assert ds.x[legacy][FEATURE_NAMES.index("finding_count")] == 1.0
    similar = baseline_similar_types(ds, ds.node_names.index("com.example.service.PaymentService"))
    assert len(similar) == 5 and all(0 <= score <= 1.0001 for _, score in similar)
    with pytest.raises(RuntimeError):
        ds.to_pyg()  # torch is intentionally not installed


def test_api_key_and_rate_limit(
    client: TestClient, scanned_fixture: ScanSummary, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = scanned_fixture.repository_id
    monkeypatch.setenv("API_KEYS", "k1,k2")
    get_settings.cache_clear()
    assert client.get(f"/api/v1/repositories/{repo}").status_code == 401
    assert client.get(f"/api/v1/repositories/{repo}", headers={"x-api-key": "wrong"}).status_code == 401
    ok = client.get(f"/api/v1/repositories/{repo}", headers={"x-api-key": "k2"})
    assert ok.status_code == 200 and ok.headers["x-request-id"]
    assert client.get("/health").status_code == 200  # liveness is never gated

    monkeypatch.setenv("LLM_RATE_LIMIT_PER_MINUTE", "2")
    get_settings.cache_clear()
    statuses = [
        client.post(
            f"/api/v1/repositories/{repo}/questions", json={"question": "architecture"}, headers={"x-api-key": "k1"}
        ).status_code
        for _ in range(3)
    ]
    assert statuses[:2] == [503, 503] and statuses[2] == 429  # LLM disabled -> 503, third call rate limited


def test_scan_reports_incremental_diff_and_stage_timings(
    session_factory: sessionmaker[Session], test_settings: Settings, tmp_path
) -> None:
    import shutil

    from packages.ingestion.pipeline import scan_local_repository
    from tests.conftest import FIXTURE_REPO

    root = tmp_path / "repo"
    shutil.copytree(FIXTURE_REPO, root)
    first = scan_local_repository(root, session_factory=session_factory, settings=test_settings)
    assert first.stats["incremental"]["previous_revision_id"] is None
    assert set(first.stats["stage_seconds"]) >= {
        "discovery",
        "parsing",
        "resolving",
        "graph",
        "indexing",
        "static_analysis",
        "git_history",
    }
    target = root / "src/main/java/com/example/model/Order.java"
    target.write_text(target.read_text() + "\n// edited\n")
    (root / "src/main/java/com/example/model/Extra.java").write_text("package com.example.model; public class Extra {}")
    second = scan_local_repository(root, session_factory=session_factory, settings=test_settings)
    inc = second.stats["incremental"]
    assert inc["previous_revision_id"] == str(first.revision_id)
    assert inc["changed"] == 1 and inc["added"] == 1 and inc["removed"] == 0 and inc["unchanged"] == 9
    assert second.stats["embeddings_reused"] > 0 and second.stats["embeddings_computed"] >= 1
    with session_factory() as s:
        assert RevisionStore(s).get(first.revision_id).state == "SUPERSEDED"
