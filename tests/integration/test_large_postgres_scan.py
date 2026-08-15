"""Opt-in regression against the real PostgreSQL/psycopg bind limit."""

from __future__ import annotations

import os
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.schema import CreateSchema, DropSchema

from packages.core.enums import AnalysisRunStatus, AnalysisStage, EdgeType, ResolutionStatus, RevisionState
from packages.graph.loader import load_revision_graph
from packages.ingestion.pipeline import scan_local_repository
from packages.storage.database import make_engine, make_session_factory
from packages.storage.models import Base
from packages.storage.models.analysis import CodeChunkRow
from packages.storage.models.core import SymbolVersionRow
from packages.storage.repositories.core import AnalysisRunStore, EdgeStore, ReferenceStore, RevisionStore
from tests.conftest import FIXTURE_REPO


@pytest.fixture
def postgres_factory():
    url = os.getenv("CODEGRAPH_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("set CODEGRAPH_TEST_POSTGRES_URL to run the PostgreSQL regression")
    engine = make_engine(url)
    try:
        assert engine.dialect.name == "postgresql" and engine.dialect.driver == "psycopg"
        schema = f"codegraph_test_{uuid4().hex}"
        with engine.begin() as connection:
            connection.execute(CreateSchema(schema))
        try:
            isolated = engine.execution_options(schema_translate_map={None: schema})
            Base.metadata.create_all(isolated)
            yield make_session_factory(isolated)
        finally:
            with engine.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
    finally:
        engine.dispose()


@pytest.mark.integration
def test_scan_above_postgres_bind_limit(postgres_factory, test_settings, tmp_path):
    (tmp_path / "Target.java").write_text(
        "package example;\nclass Target { static void hit() {} }\n", encoding="utf-8"
    )
    file_count, methods, calls_per_method = 260, 8, 32
    for i in range(file_count):
        body = "".join(
            f"  void method{j}() {{\n" + "    Target.hit();\n" * calls_per_method + "  }\n"
            for j in range(methods)
        )
        (tmp_path / f"Caller{i}.java").write_text(
            f"package example;\nclass Caller{i} {{\n{body}  void missing() {{ absent(); }}\n}}\n", encoding="utf-8"
        )

    settings = test_settings.model_copy(update={"lexical_scan_batch_files": 32})
    progress = []
    summary = scan_local_repository(
        tmp_path, session_factory=postgres_factory, settings=settings, on_progress=progress.append
    )
    assert summary.status is AnalysisRunStatus.SUCCEEDED, (summary.error or "")[:300]
    resolved = file_count * methods * calls_per_method
    assert summary.stats["resolved_calls"] == resolved > 65_535
    assert summary.stats["unresolved_calls"] == file_count
    assert summary.stats["chunks"] > 0
    indexed = [e for e in progress if e.stage == AnalysisStage.INDEXING and e.state == "running"]
    assert indexed[-1].processed == indexed[-1].total == file_count + 1
    with postgres_factory() as session:
        active = RevisionStore(session).get_active(summary.repository_id)
        assert active is not None and active.id == summary.revision_id and active.state == RevisionState.ACTIVE
        assert ReferenceStore(session).status_counts(active.id)[ResolutionStatus.UNRESOLVED] == file_count
        graph = load_revision_graph(session, active.id)
        calls = [edge for edge in graph.edges.values() if edge.edge_type is EdgeType.CALLS]
        assert len(calls) == resolved
        first_method = [
            edge for edge in calls
            if graph.node(edge.source_symbol_version_id).qualified_name == "example.Caller0.method0()"
        ]
        assert {edge.start_line for edge in first_method} == set(range(4, 4 + calls_per_method))
        assert all(
            edge.reference_id and edge.file_path == "Caller0.java" and edge.end_line == edge.start_line
            and graph.node(edge.target_symbol_version_id).qualified_name == "example.Target.hit()"
            for edge in first_method
        )
        chunk = session.scalar(
            select(CodeChunkRow.content)
            .join(SymbolVersionRow, SymbolVersionRow.id == CodeChunkRow.symbol_version_id)
            .where(CodeChunkRow.revision_id == active.id, SymbolVersionRow.qualified_name == "example.Caller0.method0()")
        )
        assert chunk is not None and "Dependencies: example.Target.hit()\n" in chunk


@pytest.mark.integration
def test_postgres_publication_error_rolls_back(postgres_factory, test_settings, monkeypatch, caplog):
    good = scan_local_repository(FIXTURE_REPO, session_factory=postgres_factory, settings=test_settings)
    assert good.status is AnalysisRunStatus.SUCCEEDED, good.error
    original = RevisionStore.publish

    def fail_after_switch(store, revision):
        original(store, revision)
        store.s.execute(text("SELECT CAST(:payload AS INTEGER) /* private SQL marker */"), {"payload": "private value"})

    monkeypatch.setattr(RevisionStore, "publish", fail_after_switch)
    failed = scan_local_repository(FIXTURE_REPO, session_factory=postgres_factory, settings=test_settings)
    assert failed.status is AnalysisRunStatus.FAILED
    assert failed.error is not None and "PUBLISHING:" in failed.error and "SQLSTATE 22P02" in failed.error
    logged_errors = [getattr(record, "error", "") for record in caplog.records]
    assert failed.error in logged_errors
    assert all("private" not in message and len(message) < 300 for message in logged_errors)
    assert all(record.exc_info is None for record in caplog.records if record.message == "scan.failed")
    with postgres_factory() as session:
        revisions = RevisionStore(session)
        assert revisions.get(failed.revision_id).state == RevisionState.FAILED
        assert EdgeStore(session).count_by_type(failed.revision_id) == {}
        active = revisions.get_active(good.repository_id)
        assert active is not None and active.id == good.revision_id
        assert EdgeStore(session).count_by_type(active.id)[EdgeType.CALLS] > 0
        run = AnalysisRunStore(session).get(failed.analysis_run_id)
        assert run is not None and run.stage == AnalysisStage.PUBLISHING
        assert run.error_code == "InvalidTextRepresentation" and run.error_message == failed.error


@pytest.mark.integration
def test_postgres_copy_error_rolls_back(postgres_factory, test_settings, monkeypatch):
    original = EdgeStore.insert_many

    def corrupt_target(store, rows):
        first, *rest = rows
        original(store, [{**first, "target_symbol_version_id": uuid4()}, *rest])

    monkeypatch.setattr(EdgeStore, "insert_many", corrupt_target)
    failed = scan_local_repository(FIXTURE_REPO, session_factory=postgres_factory, settings=test_settings)
    assert failed.status is AnalysisRunStatus.FAILED
    assert failed.error is not None and "GRAPH:" in failed.error and "SQLSTATE 23503" in failed.error
    assert "COPY" not in failed.error and "Key (" not in failed.error
    with postgres_factory() as session:
        assert RevisionStore(session).get(failed.revision_id).state == RevisionState.FAILED
        assert RevisionStore(session).get_active(failed.repository_id) is None
        assert ReferenceStore(session).status_counts(failed.revision_id) == {}
