from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from packages.core.enums import AnalysisStage, EdgeType, ParseStatus, ResolutionStatus, RevisionState
from packages.graph.loader import load_revision_graph
from packages.graph.queries import get_callees, get_callers
from packages.ingestion.pipeline import ScanSummary, scan_local_repository
from packages.ingestion.progress import ScanProgress
from packages.storage.models.core import EdgeRow
from packages.storage.repositories.core import (
    AnalysisRunStore,
    FileStore,
    ReferenceStore,
    RepositoryStore,
    RevisionStore,
    SymbolStore,
)
from tests.conftest import FIXTURE_REPO
from tests.fixtures.expected_fixture_graph import (
    CLASS_COUNT,
    EXPECTED_IMPLEMENTS,
    EXPECTED_NON_RESOLVED_CALL_TEXTS,
    EXPECTED_OVERRIDES,
    EXPECTED_RESOLVED_CALLS,
    FILE_COUNT,
    INTERFACE_COUNT,
    TOP_LEVEL_TYPES,
)


def _edges_by_type(graph, edge_type: EdgeType) -> set[tuple[str, str]]:
    return {
        (graph.node(e.source_symbol_version_id).qualified_name, graph.node(e.target_symbol_version_id).qualified_name)
        for e in graph.edges.values()
        if e.edge_type is edge_type
    }


def test_scan_persists_files_and_symbols(scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]) -> None:
    stats = scanned_fixture.stats
    assert stats["files_discovered"] == FILE_COUNT  # target/ is ignored, README is unsupported
    assert stats["files_parsed"] == FILE_COUNT - 1 and stats["files_partial"] == 1
    assert stats["classes"] == CLASS_COUNT and stats["interfaces"] == INTERFACE_COUNT
    with session_factory() as s:
        files = FileStore(s).list(scanned_fixture.revision_id)
        assert {f.path for f in files} >= {"src/main/java/com/example/service/OrderService.java"}
        assert all("\\" not in f.path for f in files)
        broken = next(f for f in files if f.path.endswith("Broken.java"))
        assert broken.parse_status == ParseStatus.PARTIAL and broken.diagnostics
        kinds = SymbolStore(s).count_by_kind(scanned_fixture.revision_id)
        assert kinds["CLASS"] == CLASS_COUNT and kinds["INTERFACE"] == INTERFACE_COUNT
        types = {
            sv.qualified_name
            for sv in SymbolStore(s).list_versions(scanned_fixture.revision_id)
            if sv.kind in {"CLASS", "INTERFACE"}
        }
        assert types == TOP_LEVEL_TYPES


def test_revision_published_and_run_succeeded(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    with session_factory() as s:
        rev = RevisionStore(s).get(scanned_fixture.revision_id)
        assert rev.state == RevisionState.ACTIVE
        run = AnalysisRunStore(s).get(scanned_fixture.analysis_run_id)
        assert run is not None and run.status == "SUCCEEDED" and run.stage == "PUBLISHING"
        assert RevisionStore(s).get_active(scanned_fixture.repository_id).id == rev.id


def test_resolved_call_edges_match_expected(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    with session_factory() as s:
        graph = load_revision_graph(s, scanned_fixture.revision_id)
    calls = _edges_by_type(graph, EdgeType.CALLS)
    missing = EXPECTED_RESOLVED_CALLS - calls
    assert not missing, f"missing resolved calls: {missing}"
    assert EXPECTED_IMPLEMENTS <= _edges_by_type(graph, EdgeType.IMPLEMENTS)
    assert EXPECTED_OVERRIDES <= _edges_by_type(graph, EdgeType.OVERRIDES)
    for edge in graph.edges.values():
        assert edge.resolution_status is ResolutionStatus.RESOLVED  # edges only for known targets


def test_external_and_chained_calls_stay_unresolved(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    with session_factory() as s:
        refs = ReferenceStore(s).list(scanned_fixture.revision_id)
    by_text = {r.text: r for r in refs if r.reference_kind == "CALL"}
    for text in EXPECTED_NON_RESOLVED_CALL_TEXTS:
        assert text in by_text, text
        assert by_text[text].resolution_status != ResolutionStatus.RESOLVED
        assert by_text[text].target_symbol_version_id is None
    assert by_text["store.put(order.getId(), order)"].resolution_status == ResolutionStatus.EXTERNAL
    assert by_text['LOGGER.info("processing order " + order.getId())'].resolution_status == ResolutionStatus.EXTERNAL


def test_callers_and_callees_direction(scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]) -> None:
    with session_factory() as s:
        graph = load_revision_graph(s, scanned_fixture.revision_id)
        process_order = SymbolStore(s).find_by_qualified_name(
            scanned_fixture.revision_id, "com.example.service.OrderService.processOrder(Order)"
        )[0]
    callers = {r.source.qualified_name for r in get_callers(graph, process_order.id)}
    callees = {r.target.qualified_name for r in get_callees(graph, process_order.id)}
    assert callers == {"com.example.controller.OrderController.submit(String,double,String)"}
    assert "com.example.service.PaymentService.processPayment(Order)" in callees
    assert "com.example.controller.OrderController.submit(String,double,String)" not in callees


def test_rescan_supersedes_previous_revision(session_factory: sessionmaker[Session], test_settings) -> None:
    first = scan_local_repository(FIXTURE_REPO, session_factory=session_factory, settings=test_settings)
    second = scan_local_repository(FIXTURE_REPO, session_factory=session_factory, settings=test_settings)
    assert first.repository_id == second.repository_id
    with session_factory() as s:
        assert RevisionStore(s).get(first.revision_id).state == RevisionState.SUPERSEDED
        assert RevisionStore(s).get(second.revision_id).state == RevisionState.ACTIVE
        # Stable symbol identity carries across revisions.
        a = SymbolStore(s).find_by_qualified_name(first.revision_id, "com.example.model.Order")[0]
        b = SymbolStore(s).find_by_qualified_name(second.revision_id, "com.example.model.Order")[0]
        assert a.symbol_id == b.symbol_id and a.id != b.id


def test_scan_progress_reports_fallback_and_skips(session_factory, test_settings, tmp_path) -> None:
    (tmp_path / "A.java").write_text("class A { void start() { missing(); } }", encoding="utf-8")
    (tmp_path / "B.java").write_text("class B {}", encoding="utf-8")
    settings = test_settings.model_copy(update={
        "java_resolver_mode": "auto",
        "java_resolver_jar": tmp_path / "missing.jar",
        "embeddings_enabled": False,
        "git_history_enabled": False,
        "max_repository_files": 1,
    })
    events: list[ScanProgress] = []

    def capture(event: ScanProgress) -> None:
        if event.stage == AnalysisStage.PUBLISHING and event.state == "completed":
            with session_factory() as session:
                assert RevisionStore(session).list(repo_id)[0].state == RevisionState.ACTIVE
        events.append(event)

    with session_factory.begin() as session:
        repo_id = RepositoryStore(session).create("progress-test").id
    summary = scan_local_repository(
        tmp_path, repository_id=repo_id, session_factory=session_factory, settings=settings, on_progress=capture
    )
    assert summary.status == "SUCCEEDED", summary.error
    assert events[-1].stage == AnalysisStage.PUBLISHING and events[-1].state == "completed"
    assert [e.elapsed_seconds for e in events] == sorted(e.elapsed_seconds for e in events)
    completed = {e.stage: e for e in events if e.state == "completed"}
    discovery = completed[AnalysisStage.DISCOVERY]
    assert (discovery.processed, discovery.total) == (1, 2)
    assert summary.stats["files_skipped_by_reason"] == {"max_files_exceeded": 1}
    assert summary.stats["unresolved_calls"] == 1
    assert summary.stats["resolver_coverage"] == {
        "mode": "auto", "call_sites": 1, "semantic_calls_reported": 0, "semantic_calls_applied": 0,
    }
    detail = completed[AnalysisStage.RESOLVING].detail
    assert detail and "lexical fallback" in detail and "0/1 calls" in detail
    assert {e.stage for e in events if e.state == "skipped"} == {AnalysisStage.INDEXING, AnalysisStage.GIT_HISTORY}


def test_graph_does_not_use_locations_from_another_revision(session_factory, test_settings) -> None:
    first = scan_local_repository(FIXTURE_REPO, session_factory=session_factory, settings=test_settings)
    second = scan_local_repository(FIXTURE_REPO, session_factory=session_factory, settings=test_settings)
    assert first.status == second.status == "SUCCEEDED"
    with session_factory.begin() as session:
        edges = select(EdgeRow).where(EdgeRow.edge_type == EdgeType.CALLS).limit(1)
        old = session.scalars(edges.where(EdgeRow.revision_id == first.revision_id)).one()
        current = session.scalars(edges.where(EdgeRow.revision_id == second.revision_id)).one()
        assert old.reference_id is not None
        current.reference_id = old.reference_id
        session.flush()
        graph = load_revision_graph(session, second.revision_id)
        edge = graph.edges[current.id]
        assert edge.file_path is None and edge.start_line is None and edge.end_line is None


def test_failed_scan_leaves_previous_revision_active(session_factory, test_settings, tmp_path) -> None:
    good = scan_local_repository(FIXTURE_REPO, session_factory=session_factory, settings=test_settings)
    missing = tmp_path / "gone"
    missing.mkdir()
    bad = scan_local_repository(
        missing, repository_id=good.repository_id, session_factory=session_factory, settings=test_settings
    )
    # Empty repo scans fine; simulate failure by pointing at a file instead of a directory.
    assert bad.status == "SUCCEEDED"
    file_path = tmp_path / "file.txt"
    file_path.write_text("x")
    try:
        scan_local_repository(
            file_path, repository_id=good.repository_id, session_factory=session_factory, settings=test_settings
        )
    except Exception:  # noqa: BLE001
        pass
    with session_factory() as s:
        active = RevisionStore(s).get_active(good.repository_id)
        assert active is not None and active.id == bad.revision_id
