"""Graph metrics with explicit definitions (see docs/architecture/graph-model.md).

All metrics are computed on the *type-level* graph (member edges collapsed onto their
top-level class/interface/enum) unless stated otherwise. Edge policy: DEPENDENCY_EDGE_TYPES.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

import networkx as nx

from packages.graph.builder import DEPENDENCY_EDGE_TYPES, RevisionGraph

METRICS_ALGORITHM_VERSION = "1"


@dataclass
class TypeMetrics:
    symbol_version_id: UUID
    qualified_name: str
    package: str
    fan_in: int  # distinct types depending on this type
    fan_out: int  # distinct types this type depends on
    pagerank: float
    betweenness: float
    in_cycle: bool


@dataclass
class PackageMetrics:
    package: str
    type_count: int
    afferent_coupling: int  # Ca: classes outside the package that depend on classes inside
    efferent_coupling: int  # Ce: classes inside the package that depend on classes outside
    instability: float | None  # Ce / (Ca + Ce); None when Ca + Ce == 0
    in_cycle: bool


@dataclass
class Cycle:
    level: str  # "TYPE" or "PACKAGE"
    members: list[str]
    member_ids: list[UUID] = field(default_factory=list)


@dataclass
class ArchitectureMetrics:
    algorithm_version: str
    edge_policy: list[str]
    type_metrics: list[TypeMetrics]
    package_metrics: list[PackageMetrics]
    cycles: list[Cycle]
    type_count: int
    type_edge_count: int
    package_count: int
    package_edge_count: int


def _pagerank(g: nx.DiGraph, damping: float = 0.85, max_iter: int = 100, tol: float = 1e-6) -> dict[UUID, float]:
    """Unweighted PageRank by power iteration (avoids the scipy dependency of nx.pagerank)."""
    n = g.number_of_nodes()
    if n == 0:
        return {}
    nodes = list(g.nodes)
    rank = dict.fromkeys(nodes, 1.0 / n)
    out_degree = {v: g.out_degree(v) for v in nodes}
    for _ in range(max_iter):
        dangling = sum(rank[v] for v in nodes if out_degree[v] == 0)
        new = {}
        for v in nodes:
            incoming = sum(rank[u] / out_degree[u] for u in g.predecessors(v))
            new[v] = (1 - damping) / n + damping * (incoming + dangling / n)
        delta = sum(abs(new[v] - rank[v]) for v in nodes)
        rank = new
        if delta < n * tol:
            break
    return rank


def dependency_cycles(graph: nx.DiGraph) -> list[set]:
    return [c for c in nx.strongly_connected_components(graph) if len(c) > 1]


def compute_architecture_metrics(graph: RevisionGraph) -> ArchitectureMetrics:
    tg = graph.type_level_graph()
    pg = graph.package_level_graph()

    pagerank = _pagerank(tg)
    betweenness = nx.betweenness_centrality(tg) if tg.number_of_nodes() else {}
    type_cycles = dependency_cycles(tg)
    in_type_cycle = set().union(*type_cycles) if type_cycles else set()
    pkg_cycles = dependency_cycles(pg)
    in_pkg_cycle = set().union(*pkg_cycles) if pkg_cycles else set()

    type_metrics = [
        TypeMetrics(
            symbol_version_id=n,
            qualified_name=graph.node(n).qualified_name,
            package=graph.package_of(n),
            fan_in=tg.in_degree(n),
            fan_out=tg.out_degree(n),
            pagerank=round(pagerank.get(n, 0.0), 6),
            betweenness=round(betweenness.get(n, 0.0), 6),
            in_cycle=n in in_type_cycle,
        )
        for n in tg.nodes
    ]
    type_metrics.sort(key=lambda m: (-m.fan_in, -m.pagerank, m.qualified_name))

    # Martin coupling on top-level types grouped by package.
    types_by_pkg: dict[str, set[UUID]] = {}
    for n in tg.nodes:
        types_by_pkg.setdefault(graph.package_of(n), set()).add(n)
    package_metrics: list[PackageMetrics] = []
    for pkg, members in sorted(types_by_pkg.items()):
        ca_types = {s for t in members for s in tg.predecessors(t) if s not in members}
        ce_types = {s for s in members if any(t not in members for t in tg.successors(s))}
        ca, ce = len(ca_types), len(ce_types)
        package_metrics.append(
            PackageMetrics(
                package=pkg,
                type_count=len(members),
                afferent_coupling=ca,
                efferent_coupling=ce,
                instability=None if ca + ce == 0 else round(ce / (ca + ce), 4),
                in_cycle=pkg in in_pkg_cycle,
            )
        )

    cycles = [
        Cycle("TYPE", sorted(graph.node(n).qualified_name for n in c), sorted(c, key=str)) for c in type_cycles
    ] + [Cycle("PACKAGE", sorted(c)) for c in pkg_cycles]

    return ArchitectureMetrics(
        algorithm_version=METRICS_ALGORITHM_VERSION,
        edge_policy=sorted(t.value for t in DEPENDENCY_EDGE_TYPES),
        type_metrics=type_metrics,
        package_metrics=package_metrics,
        cycles=cycles,
        type_count=tg.number_of_nodes(),
        type_edge_count=tg.number_of_edges(),
        package_count=pg.number_of_nodes(),
        package_edge_count=pg.number_of_edges(),
    )
