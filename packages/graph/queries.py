"""Deterministic graph queries. All functions are revision-scoped through `RevisionGraph`."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from uuid import UUID

import networkx as nx

from packages.core.enums import EdgeType
from packages.core.models.graph import DependencyReport, GraphEdge, GraphNode, Relationship
from packages.graph.builder import (
    DEPENDENCY_EDGE_TYPES,
    IMPACT_EDGE_TYPES,
    TYPE_KINDS,
    RevisionGraph,
)

CALL_TYPES = frozenset({EdgeType.CALLS})


def _rel(graph: RevisionGraph, edge: GraphEdge, depth: int = 1) -> Relationship:
    return Relationship(
        edge=edge,
        source=graph.node(edge.source_symbol_version_id),
        target=graph.node(edge.target_symbol_version_id),
        depth=depth,
    )


def get_callers(graph: RevisionGraph, node_id: UUID) -> list[Relationship]:
    return [_rel(graph, e) for e in graph.in_edges(node_id, CALL_TYPES)]


def get_callees(graph: RevisionGraph, node_id: UUID) -> list[Relationship]:
    return [_rel(graph, e) for e in graph.out_edges(node_id, CALL_TYPES)]


def get_dependencies(
    graph: RevisionGraph,
    node_id: UUID,
    *,
    depth: int = 1,
    edge_types: frozenset[EdgeType] = DEPENDENCY_EDGE_TYPES,
    limit: int = 200,
) -> tuple[list[Relationship], bool]:
    return _traverse(graph, node_id, depth=depth, edge_types=edge_types, limit=limit, reverse=False)


def get_dependents(
    graph: RevisionGraph,
    node_id: UUID,
    *,
    depth: int = 1,
    edge_types: frozenset[EdgeType] = DEPENDENCY_EDGE_TYPES,
    limit: int = 200,
) -> tuple[list[Relationship], bool]:
    return _traverse(graph, node_id, depth=depth, edge_types=edge_types, limit=limit, reverse=True)


def _traverse(
    graph: RevisionGraph,
    start: UUID,
    *,
    depth: int,
    edge_types: frozenset[EdgeType],
    limit: int,
    reverse: bool,
) -> tuple[list[Relationship], bool]:
    """BFS with per-relationship depth; returns (relationships, truncated).

    For type nodes (class/interface/enum) the traversal starts from the type *and its members*,
    since Java dependencies are expressed at member level; edges internal to the type are skipped.
    """
    if not graph.has_node(start):
        return [], False
    seeds = [start]
    if graph.node(start).kind in TYPE_KINDS:
        seeds += sorted(graph.descendants(start), key=str)
    seed_set = set(seeds)
    results: list[Relationship] = []
    visited_nodes = set(seeds)
    frontier: deque[tuple[UUID, int]] = deque((s, 0) for s in seeds)
    truncated = False
    while frontier:
        node_id, d = frontier.popleft()
        if d >= depth:
            continue
        edges = graph.in_edges(node_id, edge_types) if reverse else graph.out_edges(node_id, edge_types)
        for edge in sorted(edges, key=lambda e: (e.edge_type.value, str(e.edge_id))):
            nxt = edge.source_symbol_version_id if reverse else edge.target_symbol_version_id
            if d == 0 and nxt in seed_set:
                continue  # intra-type relationship, not a dependency of the type
            if len(results) >= limit:
                truncated = True
                return results, truncated
            results.append(_rel(graph, edge, d + 1))
            if nxt not in visited_nodes:
                visited_nodes.add(nxt)
                frontier.append((nxt, d + 1))
    return results, truncated


def dependency_report(
    graph: RevisionGraph,
    node_id: UUID,
    *,
    unresolved_reference_count: int = 0,
    reference_status_counts: dict[str, int] | None = None,
) -> DependencyReport:
    deps, _ = get_dependencies(graph, node_id)
    dependents, _ = get_dependents(graph, node_id)
    return DependencyReport(
        revision_id=graph.revision_id,
        target=graph.node(node_id),
        callers=get_callers(graph, node_id),
        callees=get_callees(graph, node_id),
        dependencies=deps,
        dependents=dependents,
        unresolved_reference_count=unresolved_reference_count,
        reference_status_counts=reference_status_counts or {},
    )


def find_dependency_path(
    graph: RevisionGraph,
    source: UUID,
    target: UUID,
    *,
    edge_types: frozenset[EdgeType] = DEPENDENCY_EDGE_TYPES,
    max_length: int = 8,
) -> list[Relationship] | None:
    """Shortest dependency path; members are expanded to include their CONTAINS children
    so a path from a class reaches through its methods."""
    if not (graph.has_node(source) and graph.has_node(target)):
        return None
    sub = nx.DiGraph()
    for edge in graph.edges.values():
        if edge.edge_type in edge_types or edge.edge_type is EdgeType.CONTAINS:
            s, t = edge.source_symbol_version_id, edge.target_symbol_version_id
            if not sub.has_edge(s, t):
                sub.add_edge(s, t, edge_id=edge.edge_id)
    target_set = {target} | graph.descendants(target)
    try:
        lengths, paths = nx.single_source_dijkstra(sub, source, cutoff=max_length, weight=None)
    except nx.NetworkXNoPath:
        return None
    best: list[UUID] | None = None
    for t in target_set:
        if t in paths and (best is None or len(paths[t]) < len(best)):
            best = paths[t]
    if best is None or len(best) < 2:
        return None
    rels: list[Relationship] = []
    for i, (a, b) in enumerate(zip(best, best[1:], strict=False)):
        edge = graph.edges[sub[a][b]["edge_id"]]
        rels.append(_rel(graph, edge, i + 1))
    return rels


@dataclass
class ImpactNode:
    node: GraphNode
    depth: int
    via: GraphEdge  # the edge that brought the node into the impact set
    path: list[UUID] = field(default_factory=list)


@dataclass
class ImpactResult:
    target: GraphNode
    seeds: list[UUID]
    direct: list[ImpactNode]
    transitive: list[ImpactNode]
    truncated: bool
    depth: int
    edge_types: list[str]


def impact_analysis(
    graph: RevisionGraph,
    node_id: UUID,
    *,
    depth: int = 3,
    edge_types: frozenset[EdgeType] = IMPACT_EDGE_TYPES,
    limit: int = 500,
) -> ImpactResult:
    """Potentially affected set: reverse traversal from the target and everything it contains."""
    target = graph.node(node_id)
    seeds = [node_id, *sorted(graph.descendants(node_id), key=str)]
    seed_set = set(seeds)
    found: dict[UUID, ImpactNode] = {}
    frontier: deque[tuple[UUID, int, list[UUID]]] = deque((s, 0, [s]) for s in seeds)
    truncated = False
    while frontier:
        current, d, path = frontier.popleft()
        if d >= depth:
            continue
        for edge in sorted(graph.in_edges(current, edge_types), key=lambda e: str(e.edge_id)):
            src = edge.source_symbol_version_id
            if src in seed_set or src in found:
                continue
            if len(found) >= limit:
                truncated = True
                break
            found[src] = ImpactNode(graph.node(src), d + 1, edge, [*path, src])
            frontier.append((src, d + 1, [*path, src]))
        if truncated:
            break
    direct = [n for n in found.values() if n.depth == 1]
    transitive = [n for n in found.values() if n.depth > 1]
    return ImpactResult(target, seeds, direct, transitive, truncated, depth, sorted(t.value for t in edge_types))
