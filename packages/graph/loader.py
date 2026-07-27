"""Load a revision's nodes/edges from storage into a `RevisionGraph`."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Session

from packages.graph.builder import RevisionGraph
from packages.storage.repositories.core import (
    EdgeStore,
    FileStore,
    ReferenceStore,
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
    edge_rows = EdgeStore(session).list(revision_id)
    refs = ReferenceStore(session).by_ids(e.reference_id for e in edge_rows if e.reference_id)
    edges = []
    for e in edge_rows:
        ref = refs.get(e.reference_id) if e.reference_id else None
        edges.append(to_graph_edge(e, ref, paths.get(ref.file_id) if ref else None))
    return RevisionGraph(revision_id, nodes, edges)
