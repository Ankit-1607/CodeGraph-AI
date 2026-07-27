from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

import networkx as nx

from packages.core.enums import EdgeType, SymbolKind
from packages.core.models.graph import GraphEdge, GraphNode

# Edge policy (documented in docs/architecture/graph-model.md):
# "dependency" = outgoing structural/behavioural reliance on another symbol.
DEPENDENCY_EDGE_TYPES: frozenset[EdgeType] = frozenset(
    {EdgeType.CALLS, EdgeType.USES, EdgeType.IMPORTS, EdgeType.EXTENDS, EdgeType.IMPLEMENTS}
)
# Impact traversal additionally follows OVERRIDES (implementations depend on their contract).
IMPACT_EDGE_TYPES: frozenset[EdgeType] = DEPENDENCY_EDGE_TYPES | {EdgeType.OVERRIDES}
TYPE_KINDS: frozenset[SymbolKind] = frozenset({SymbolKind.CLASS, SymbolKind.INTERFACE, SymbolKind.ENUM})


class RevisionGraph:
    """Directed multigraph: nodes are symbol-version ids, parallel edges keyed by edge id."""

    def __init__(self, revision_id: UUID, nodes: Iterable[GraphNode], edges: Iterable[GraphEdge]) -> None:
        self.revision_id = revision_id
        self.g: nx.MultiDiGraph = nx.MultiDiGraph()
        self.nodes: dict[UUID, GraphNode] = {}
        self.edges: dict[UUID, GraphEdge] = {}
        for node in nodes:
            self.nodes[node.symbol_version_id] = node
            self.g.add_node(node.symbol_version_id)
        for edge in edges:
            if edge.source_symbol_version_id not in self.nodes or edge.target_symbol_version_id not in self.nodes:
                continue  # never relate nodes outside this revision
            self.edges[edge.edge_id] = edge
            self.g.add_edge(
                edge.source_symbol_version_id,
                edge.target_symbol_version_id,
                key=edge.edge_id,
                edge_type=edge.edge_type,
            )
        self._owner_cache: dict[UUID, UUID] = {}

    # -- structure ---------------------------------------------------------------------------

    def has_node(self, node_id: UUID) -> bool:
        return node_id in self.nodes

    def node(self, node_id: UUID) -> GraphNode:
        return self.nodes[node_id]

    def out_edges(self, node_id: UUID, types: frozenset[EdgeType] | None = None) -> list[GraphEdge]:
        if node_id not in self.nodes:
            return []
        result = [self.edges[k] for _, _, k in self.g.out_edges(node_id, keys=True)]
        return [e for e in result if types is None or e.edge_type in types]

    def in_edges(self, node_id: UUID, types: frozenset[EdgeType] | None = None) -> list[GraphEdge]:
        if node_id not in self.nodes:
            return []
        result = [self.edges[k] for _, _, k in self.g.in_edges(node_id, keys=True)]
        return [e for e in result if types is None or e.edge_type in types]

    def children(self, node_id: UUID) -> list[UUID]:
        return [e.target_symbol_version_id for e in self.out_edges(node_id, frozenset({EdgeType.CONTAINS}))]

    def descendants(self, node_id: UUID) -> set[UUID]:
        seen: set[UUID] = set()
        stack = [node_id]
        while stack:
            current = stack.pop()
            for child in self.children(current):
                if child not in seen:
                    seen.add(child)
                    stack.append(child)
        return seen

    def owning_type(self, node_id: UUID) -> UUID:
        """Top-level type (class/interface/enum) that contains the node; the node itself if none."""
        if node_id in self._owner_cache:
            return self._owner_cache[node_id]
        current = node_id
        top_type = node_id if self.nodes[node_id].kind in TYPE_KINDS else None
        visited = {current}
        while True:
            parent = self.nodes[current].parent_symbol_version_id
            if parent is None or parent not in self.nodes or parent in visited:
                break
            visited.add(parent)
            if self.nodes[parent].kind in TYPE_KINDS:
                top_type = parent
            current = parent
        owner = top_type if top_type is not None else node_id
        self._owner_cache[node_id] = owner
        return owner

    def package_of(self, node_id: UUID) -> str:
        return self.nodes[node_id].package or "<default>"

    def type_level_graph(self, types: frozenset[EdgeType] = DEPENDENCY_EDGE_TYPES) -> nx.DiGraph:
        """Collapse member-level edges onto their owning top-level types (self-loops dropped)."""
        tg: nx.DiGraph = nx.DiGraph()
        for node_id, node in self.nodes.items():
            if node.kind in TYPE_KINDS and self.owning_type(node_id) == node_id:
                tg.add_node(node_id)
        for edge in self.edges.values():
            if edge.edge_type not in types:
                continue
            s = self.owning_type(edge.source_symbol_version_id)
            t = self.owning_type(edge.target_symbol_version_id)
            if s == t or s not in tg or t not in tg:
                continue
            if tg.has_edge(s, t):
                tg[s][t]["weight"] += 1
            else:
                tg.add_edge(s, t, weight=1)
        return tg

    def package_level_graph(self, types: frozenset[EdgeType] = DEPENDENCY_EDGE_TYPES) -> nx.DiGraph:
        pg: nx.DiGraph = nx.DiGraph()
        for node_id in self.nodes:
            pg.add_node(self.package_of(node_id))
        for edge in self.edges.values():
            if edge.edge_type not in types:
                continue
            s = self.package_of(edge.source_symbol_version_id)
            t = self.package_of(edge.target_symbol_version_id)
            if s == t:
                continue
            if pg.has_edge(s, t):
                pg[s][t]["weight"] += 1
            else:
                pg.add_edge(s, t, weight=1)
        return pg
