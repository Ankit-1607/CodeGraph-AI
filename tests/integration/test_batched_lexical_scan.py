from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from packages.graph.loader import load_revision_graph
from packages.ingestion import pipeline
from packages.storage.models.analysis import CodeChunkRow, FindingRow
from packages.storage.repositories.core import FileStore, ReferenceStore, RevisionStore, SymbolStore
from tests.conftest import FIXTURE_REPO


def _snapshot(factory, revision_id):
    with factory() as session:
        versions = SymbolStore(session).list_versions(revision_id)
        identities = {v.id: (v.file.path, v.qualified_name, v.start_line) for v in versions}
        paths = FileStore(session).path_map(revision_id)
        refs = {}
        for ref in ReferenceStore(session).list(revision_id):
            evidence = dict(ref.evidence or {})
            if "candidates" in evidence:
                evidence["candidates"] = [identities[UUID(s)] for s in evidence["candidates"]]
            refs[ref.id] = (
                paths[ref.file_id],
                identities.get(ref.source_symbol_version_id), identities.get(ref.target_symbol_version_id),
                ref.reference_kind, ref.text, ref.resolution_status, ref.confidence,
                ref.start_line, ref.end_line, ref.start_column, ref.end_column,
                json.dumps(evidence, sort_keys=True),
            )
        graph = load_revision_graph(session, revision_id)
        findings = session.scalars(select(FindingRow).where(FindingRow.revision_id == revision_id))
        chunks = session.scalars(select(CodeChunkRow).where(CodeChunkRow.revision_id == revision_id))
        return (
            Counter(refs.values()),
            Counter(
                (identities[e.source_symbol_version_id], identities[e.target_symbol_version_id], e.edge_type,
                 e.resolution_status, e.confidence, e.file_path, e.start_line, e.end_line, refs.get(e.reference_id))
                for e in graph.edges.values()
            ),
            Counter((f.rule_id, f.file_path, f.start_line, f.end_line) for f in findings),
            Counter((identities[c.symbol_version_id], c.content, c.content_hash) for c in chunks),
        )


def test_one_file_batches_preserve_revision_graph_and_index(session_factory, test_settings):
    baseline = pipeline.scan_local_repository(FIXTURE_REPO, session_factory=session_factory, settings=test_settings)
    settings = test_settings.model_copy(update={"lexical_scan_batch_files": 1})
    batched = pipeline.scan_local_repository(FIXTURE_REPO, session_factory=session_factory, settings=settings)
    assert baseline.status == batched.status == "SUCCEEDED", batched.error
    assert batched.stats["resolved_calls"] > 0 and batched.stats["unresolved_calls"] > 0
    for key in ("resolution", "edges_by_type", "findings_by_rule", "references", "symbols", "chunks"):
        assert baseline.stats[key] == batched.stats[key]
    assert batched.stats["embeddings_reused"] == batched.stats["chunks"]
    assert _snapshot(session_factory, baseline.revision_id) == _snapshot(session_factory, batched.revision_id)


def test_cross_batch_overloads_inheritance_and_cycle(session_factory, test_settings, tmp_path):
    sources = {
        "A.java": """package sample;
class A extends Z {
  void base() {}
  void run() {
    super.base();
    Z.other();
    same(1);
    absent();
  }
}
""",
        "Z.java": """package sample;
class Z {
  void base() {}
  static void other() { A a = new A(); a.base(); }
  void same(int value) {}
  void same(String value) {}
}
""",
    }
    for name, source in sources.items():
        (tmp_path / name).write_text(source, encoding="utf-8")
    baseline = pipeline.scan_local_repository(tmp_path, session_factory=session_factory, settings=test_settings)
    settings = test_settings.model_copy(update={"lexical_scan_batch_files": 1})
    batched = pipeline.scan_local_repository(tmp_path, session_factory=session_factory, settings=settings)
    assert batched.status == baseline.status == "SUCCEEDED", batched.error
    assert batched.stats["ambiguous_calls"] == batched.stats["unresolved_calls"] == 1
    assert batched.stats["findings_by_rule"]["CYCLIC_DEPENDENCY"] == 2
    with session_factory() as session:
        graph = load_revision_graph(session, batched.revision_id)
        assert any(
            e.edge_type == "CALLS" and e.file_path == "A.java" and e.start_line == 5
            and graph.node(e.target_symbol_version_id).qualified_name == "sample.Z.base()"
            for e in graph.edges.values()
        )
    assert _snapshot(session_factory, baseline.revision_id) == _snapshot(session_factory, batched.revision_id)


def test_source_edit_during_batched_scan_keeps_previous_revision(session_factory, test_settings, tmp_path, monkeypatch):
    source = tmp_path / "Example.java"
    source.write_text("class Example {}", encoding="utf-8")
    settings = test_settings.model_copy(update={"lexical_scan_batch_files": 1})
    good = pipeline.scan_local_repository(tmp_path, session_factory=session_factory, settings=settings)
    assert good.status == "SUCCEEDED", good.error
    discover = pipeline.discover_files

    def discover_then_edit(root: Path, **kwargs):
        result = discover(root, **kwargs)
        source.write_text("class Edited {}", encoding="utf-8")
        return result

    monkeypatch.setattr(pipeline, "discover_files", discover_then_edit)
    bad = pipeline.scan_local_repository(tmp_path, session_factory=session_factory, settings=settings)
    assert bad.status == "FAILED" and bad.error is not None
    assert "PARSING: source files changed after discovery" in bad.error
    with session_factory() as session:
        active = RevisionStore(session).get_active(good.repository_id)
        assert active is not None and active.id == good.revision_id
