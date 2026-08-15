"""Load a revision's nodes/edges from storage into a `RevisionGraph`."""

from __future__ import annotations

from uuid import UUID

import networkx as nx
from sqlalchemy import select
from sqlalchemy.orm import Session

from packages.graph.builder import DEPENDENCY_EDGE_TYPES, TYPE_KINDS, RevisionGraph
from packages.storage.models.core import EdgeRow, SymbolVersionRow
from packages.storage.repositories.core import (
    EdgeStore,
    FileStore,
    SymbolStore,
    to_graph_edge,
    to_graph_node,
)


def load_revision_graph(session: Session, revision_id: UUID) -> RevisionGraph:
    files = FileStore(session)
    paths = files.path_map(revision_id)
    packages = files.package_map(revision_id)
    nodes = [
        to_graph_node(sv, paths.get(sv.file_id, ""), packages.get(sv.file_id))
        for sv in SymbolStore(session).list_versions(revision_id)
    ]
    edges = (
        to_graph_edge(edge, paths.get(file_id) if file_id else None, start_line, end_line)
        for edge, file_id, start_line, end_line in EdgeStore(session).with_locations(revision_id)
    )
    return RevisionGraph(revision_id, nodes, edges)


def load_type_dependencies(session: Session, revision_id: UUID) -> nx.DiGraph:
    """Unweighted type projection for static rules; do not materialize call sites."""
    parents: dict[UUID, UUID | None] = {}
    types: set[UUID] = set()
    for symbol, parent, kind in session.execute(
        select(SymbolVersionRow.id, SymbolVersionRow.parent_symbol_version_id, SymbolVersionRow.kind)
        .where(SymbolVersionRow.revision_id == revision_id)
        .execution_options(yield_per=2000)
    ):
        parents[symbol] = parent
        if kind in TYPE_KINDS:
            types.add(symbol)
    owners: dict[UUID, UUID] = {}
    for symbol in parents:
        owner = symbol if symbol in types else None
        parent = parents[symbol]
        seen = {symbol}
        while parent is not None and parent not in seen and parent in parents:
            if parent in types:
                owner = parent
            seen.add(parent)
            parent = parents[parent]
        if owner is not None:
            owners[symbol] = owner
    del parents
    graph = nx.DiGraph()
    graph.add_nodes_from(t for t in types if owners[t] == t)
    for src, dst in session.execute(
        select(EdgeRow.source_symbol_version_id, EdgeRow.target_symbol_version_id)
        .where(EdgeRow.revision_id == revision_id, EdgeRow.edge_type.in_(DEPENDENCY_EDGE_TYPES))
        .execution_options(yield_per=2000)
    ):
        source, target = owners.get(src), owners.get(dst)
        if source is not None and target is not None and source != target:
            graph.add_edge(source, target)
    return graph
