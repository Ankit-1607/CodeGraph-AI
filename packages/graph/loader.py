"""Load a revision's nodes/edges from storage into a `RevisionGraph`."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Session

from packages.graph.builder import RevisionGraph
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
