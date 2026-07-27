from __future__ import annotations

import uuid

from packages.core.enums import EdgeType, ResolutionStatus, SymbolKind
from packages.core.models.graph import GraphEdge, GraphNode
from packages.graph.builder import RevisionGraph
from packages.graph.metrics import compute_architecture_metrics
from packages.graph.queries import (
    find_dependency_path,
    get_callees,
    get_callers,
    get_dependencies,
    get_dependents,
    impact_analysis,
)


def _node(name: str, kind: SymbolKind, package: str, parent: GraphNode | None = None) -> GraphNode:
    return GraphNode(
        symbol_version_id=uuid.uuid4(),
        symbol_id=uuid.uuid4(),
        name=name.rsplit(".", 1)[-1],
        qualified_name=name,
        kind=kind,
        file_path=f"{name}.java",
        start_line=1,
        end_line=10,
        package=package,
        parent_symbol_version_id=parent.symbol_version_id if parent else None,
    )


def _edge(src: GraphNode, dst: GraphNode, t: EdgeType) -> GraphEdge:
    return GraphEdge(
        edge_id=uuid.uuid4(),
        source_symbol_version_id=src.symbol_version_id,
        target_symbol_version_id=dst.symbol_version_id,
        edge_type=t,
        resolution_status=ResolutionStatus.RESOLVED,
    )


def _build():
    a = _node("p1.A", SymbolKind.CLASS, "p1")
    a_m = _node("p1.A.m()", SymbolKind.METHOD, "p1", a)
    b = _node("p2.B", SymbolKind.CLASS, "p2")
    b_m = _node("p2.B.m()", SymbolKind.METHOD, "p2", b)
    c = _node("p2.C", SymbolKind.CLASS, "p2")
    c_m = _node("p2.C.m()", SymbolKind.METHOD, "p2", c)
    edges = [
        _edge(a, a_m, EdgeType.CONTAINS),
        _edge(b, b_m, EdgeType.CONTAINS),
        _edge(c, c_m, EdgeType.CONTAINS),
        _edge(a_m, b_m, EdgeType.CALLS),
        _edge(b_m, c_m, EdgeType.CALLS),
        _edge(c_m, a_m, EdgeType.CALLS),  # cycle A->B->C->A
    ]
    rev = uuid.uuid4()
    return RevisionGraph(rev, [a, a_m, b, b_m, c, c_m], edges), {
        "a": a,
        "a_m": a_m,
        "b": b,
        "b_m": b_m,
        "c": c,
        "c_m": c_m,
    }


def test_callers_and_callees_follow_stored_direction() -> None:
    g, n = _build()
    assert [r.target.qualified_name for r in get_callees(g, n["a_m"].symbol_version_id)] == ["p2.B.m()"]
    assert [r.source.qualified_name for r in get_callers(g, n["a_m"].symbol_version_id)] == ["p2.C.m()"]


def test_transitive_depth_and_truncation() -> None:
    g, n = _build()
    rels, truncated = get_dependencies(g, n["a_m"].symbol_version_id, depth=2)
    assert [(r.target.qualified_name, r.depth) for r in rels] == [("p2.B.m()", 1), ("p2.C.m()", 2)]
    assert truncated is False
    rels, truncated = get_dependencies(g, n["a_m"].symbol_version_id, depth=3, limit=1)
    assert len(rels) == 1 and truncated is True
    deps, _ = get_dependents(g, n["a_m"].symbol_version_id, depth=1)
    assert [r.source.qualified_name for r in deps] == ["p2.C.m()"]


def test_edges_to_nodes_outside_revision_are_dropped() -> None:
    a = _node("x.A", SymbolKind.CLASS, "x")
    foreign = _node("y.B", SymbolKind.CLASS, "y")
    g = RevisionGraph(uuid.uuid4(), [a], [_edge(a, foreign, EdgeType.USES)])
    assert g.edges == {} and get_dependencies(g, a.symbol_version_id)[0] == []


def test_path_through_contains_and_calls() -> None:
    g, n = _build()
    path = find_dependency_path(g, n["a"].symbol_version_id, n["c"].symbol_version_id)
    assert path is not None
    assert [r.edge.edge_type for r in path] == [EdgeType.CONTAINS, EdgeType.CALLS, EdgeType.CALLS]
    assert find_dependency_path(g, n["a"].symbol_version_id, uuid.uuid4()) is None


def test_impact_includes_contained_members_and_depth() -> None:
    g, n = _build()
    result = impact_analysis(g, n["b"].symbol_version_id, depth=1)
    assert {x.node.qualified_name for x in result.direct} == {"p1.A.m()"}
    assert result.transitive == []
    result = impact_analysis(g, n["b"].symbol_version_id, depth=3)
    assert {x.node.qualified_name for x in result.transitive} == {"p2.C.m()"}


def test_metrics_detect_cycle_and_instability() -> None:
    g, _ = _build()
    m = compute_architecture_metrics(g)
    assert m.type_count == 3 and m.type_edge_count == 3
    assert all(t.in_cycle for t in m.type_metrics)
    assert [c.level for c in m.cycles] == ["TYPE", "PACKAGE"]
    pkgs = {p.package: p for p in m.package_metrics}
    # p1 -> p2 (A.m calls B.m) and p2 -> p1 (C.m calls A.m): Ca=1, Ce=1 for both.
    assert pkgs["p1"].instability == 0.5 and pkgs["p2"].instability == 0.5
    assert pkgs["p1"].in_cycle and pkgs["p2"].in_cycle


def test_instability_is_none_when_isolated() -> None:
    a = _node("solo.A", SymbolKind.CLASS, "solo")
    m = compute_architecture_metrics(RevisionGraph(uuid.uuid4(), [a], []))
    assert m.package_metrics[0].instability is None
