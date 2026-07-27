from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from packages.core.enums import EdgeType, ReferenceKind, ResolutionStatus
from packages.graph.loader import load_revision_graph
from packages.ingestion.pipeline import scan_local_repository
from packages.parsers.java.parser import JavaParser
from packages.resolvers.java.hybrid_resolver import JavaSemanticResolver
from packages.resolvers.java.worker_adapter import JavaResolverError, JavaResolverUnavailableError
from packages.storage.repositories.core import RevisionStore
from tests.conftest import FIXTURE_REPO
from tests.fixtures.expected_fixture_graph import EXPECTED_RESOLVED_CALLS

WORKER_JAR = (
    Path(__file__).parents[2] / "packages" / "resolvers" / "java" / "worker" / "target" / "codegraph-java-resolver.jar"
)

SERVICE_SOURCE = """\
package demo;
public class Service {
    public String choose(String value) { return value; }
    public int choose(int value) { return value; }
}
"""

CALLER_SOURCE = """\
package demo;
public class Caller {
    private Service service;
    public void run() {
        service.choose("text");
        service.choose(1);
    }
}
"""

INHERITANCE_SOURCES = {
    "src/demo/Contract.java": """package demo; public interface Contract { String execute(String value); }""",
    "src/demo/Implementation.java": """package demo; public class Implementation implements Contract { public String execute(String value) { return value.trim(); } }""",
    "src/demo/Caller.java": """package demo; public class Caller { private Contract contract; public void run() { contract.execute("x"); } }""",
}


def _parsed_sources() -> tuple[list, dict[str, str]]:
    parser = JavaParser()
    sources = {
        "src/demo/Service.java": SERVICE_SOURCE,
        "src/demo/Caller.java": CALLER_SOURCE,
    }
    files = [parser.parse(source, path) for path, source in sources.items()]
    return files, sources


@pytest.mark.skipif(not WORKER_JAR.is_file(), reason="build the optional Java worker to run this integration test")
def test_javaparser_resolves_same_arity_overloads() -> None:
    files, sources = _parsed_sources()
    lexical = JavaSemanticResolver(mode="lexical").resolve(files)
    lexical_calls = [
        r
        for r in lexical.references
        if r.file_path == files[1].path and files[1].references[r.reference_index].reference_kind is ReferenceKind.CALL
    ]
    assert len(lexical_calls) == 2
    assert all(r.status is ResolutionStatus.AMBIGUOUS for r in lexical_calls)

    semantic = JavaSemanticResolver(mode="javaparser", jar_path=WORKER_JAR).resolve(files, sources=sources)
    calls = [
        r
        for r in semantic.references
        if r.file_path == files[1].path and files[1].references[r.reference_index].reference_kind is ReferenceKind.CALL
    ]
    assert len(calls) == 2
    assert all(r.status is ResolutionStatus.RESOLVED for r in calls)
    targets = {semantic_ref.target[1] for semantic_ref in calls if semantic_ref.target is not None}
    target_symbols = {symbol.local_id: symbol for symbol in files[0].symbols}
    assert {target_symbols[target].signature for target in targets} == {
        "choose(String)",
        "choose(int)",
    }
    assert all(r.evidence["strategy"] == "javaparser-symbol-solver" for r in calls)


def test_auto_mode_falls_back_when_worker_is_missing(tmp_path: Path) -> None:
    files, sources = _parsed_sources()
    result = JavaSemanticResolver(mode="auto", jar_path=tmp_path / "missing.jar").resolve(files, sources=sources)
    assert result.resolver_name == "java-lexical-resolver"
    assert result.warnings and "lexical fallback used" in result.warnings[0]


def test_lexical_mode_does_not_start_java_worker(tmp_path: Path) -> None:
    files, sources = _parsed_sources()
    result = JavaSemanticResolver(mode="lexical", jar_path=tmp_path / "missing.jar").resolve(files, sources=sources)
    assert result.resolver_name == "java-lexical-resolver"
    assert not result.warnings


def test_strict_mode_reports_missing_worker(tmp_path: Path) -> None:
    files, sources = _parsed_sources()
    with pytest.raises(JavaResolverUnavailableError):
        JavaSemanticResolver(mode="javaparser", jar_path=tmp_path / "missing.jar").resolve(files, sources=sources)


def test_auto_mode_falls_back_when_worker_process_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files, sources = _parsed_sources()

    def fail_worker(self, parsed_files, parsed_sources):  # noqa: ANN001, ANN202
        raise JavaResolverError("synthetic worker failure")

    monkeypatch.setattr("packages.resolvers.java.hybrid_resolver.JavaParserWorker.resolve", fail_worker)
    result = JavaSemanticResolver(mode="auto", jar_path=tmp_path / "configured.jar").resolve(files, sources=sources)
    assert result.resolver_name == "java-lexical-resolver"
    assert result.warnings and "lexical fallback used" in result.warnings[0]


def test_auto_mode_falls_back_when_worker_source_budget_is_exceeded() -> None:
    files, sources = _parsed_sources()
    result = JavaSemanticResolver(
        mode="auto",
        jar_path=WORKER_JAR,
        max_source_bytes=1,
    ).resolve(files, sources=sources)
    assert result.resolver_name == "java-lexical-resolver"
    assert result.warnings and "lexical fallback used" in result.warnings[0]


@pytest.mark.skipif(not WORKER_JAR.is_file(), reason="build the optional Java worker to run this integration test")
def test_javaparser_resolves_interface_dispatch_and_marks_jdk_calls_external() -> None:
    parser = JavaParser()
    files = [parser.parse(source, path) for path, source in INHERITANCE_SOURCES.items()]
    result = JavaSemanticResolver(mode="javaparser", jar_path=WORKER_JAR).resolve(files, sources=INHERITANCE_SOURCES)
    caller_file = next(file for file in files if file.path.endswith("Caller.java"))
    caller_refs = [
        reference
        for reference in result.references
        if reference.file_path == caller_file.path
        and caller_file.references[reference.reference_index].reference_kind is ReferenceKind.CALL
    ]
    assert len(caller_refs) == 1
    assert caller_refs[0].status is ResolutionStatus.RESOLVED
    target_file, target_local_id = caller_refs[0].target
    target = next(file for file in files if file.path == target_file).symbol_by_local_id(target_local_id)
    assert target is not None and target.qualified_name == "demo.Contract.execute(String)"

    implementation_file = next(file for file in files if file.path.endswith("Implementation.java"))
    trim_ref = next(
        result_ref
        for result_ref in result.references
        if result_ref.file_path == implementation_file.path
        and implementation_file.references[result_ref.reference_index].text == "value.trim()"
    )
    assert trim_ref.status is ResolutionStatus.EXTERNAL
    assert trim_ref.target is None


@pytest.mark.skipif(not WORKER_JAR.is_file(), reason="build the optional Java worker to run this integration test")
def test_worker_runs_inside_revision_scan_pipeline(session_factory: sessionmaker[Session], test_settings) -> None:
    settings = test_settings.model_copy(
        update={
            "java_resolver_mode": "javaparser",
            "java_resolver_jar": WORKER_JAR,
            "embeddings_enabled": False,
            "git_history_enabled": False,
        }
    )
    summary = scan_local_repository(FIXTURE_REPO, session_factory=session_factory, settings=settings)
    assert summary.status == "SUCCEEDED", summary.error
    assert summary.stats["resolver_name"] == "java-hybrid-resolver"
    assert not summary.stats["resolver_warnings"]
    with session_factory() as session:
        revision = RevisionStore(session).get(summary.revision_id)
        graph = load_revision_graph(session, revision.id)
    calls = {
        (
            graph.node(edge.source_symbol_version_id).qualified_name,
            graph.node(edge.target_symbol_version_id).qualified_name,
        )
        for edge in graph.edges.values()
        if edge.edge_type is EdgeType.CALLS
    }
    assert EXPECTED_RESOLVED_CALLS <= calls
