"""Application-facing graph service: revision resolution, cached graph loading, queries."""

from __future__ import annotations

import threading
from collections import OrderedDict
from uuid import UUID

from sqlalchemy.orm import Session

from packages.core.enums import EdgeType, ResolutionStatus, RevisionState
from packages.core.exceptions import NotFoundError, SymbolNotFoundError
from packages.core.models.graph import DependencyReport, GraphNode, Relationship
from packages.graph.builder import DEPENDENCY_EDGE_TYPES, IMPACT_EDGE_TYPES, RevisionGraph
from packages.graph.loader import load_revision_graph
from packages.graph.metrics import ArchitectureMetrics, compute_architecture_metrics
from packages.graph.queries import (
    ImpactResult,
    dependency_report,
    find_dependency_path,
    get_dependencies,
    get_dependents,
    impact_analysis,
)
from packages.storage.models.core import FileRow, RevisionRow, SymbolVersionRow
from packages.storage.repositories.core import (
    FileStore,
    ReferenceStore,
    RevisionStore,
    SymbolStore,
    to_graph_node,
)

MAX_DEPTH = 6
MAX_LIMIT = 500


class _GraphCache:
    """Published revisions are immutable, so their graphs can be cached per process."""

    def __init__(self, capacity: int = 8) -> None:
        self._items: OrderedDict[UUID, RevisionGraph] = OrderedDict()
        self._capacity = capacity
        self._lock = threading.Lock()

    def get(self, revision_id: UUID) -> RevisionGraph | None:
        with self._lock:
            g = self._items.get(revision_id)
            if g is not None:
                self._items.move_to_end(revision_id)
            return g

    def put(self, graph: RevisionGraph) -> None:
        with self._lock:
            self._items[graph.revision_id] = graph
            if len(self._items) > self._capacity:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


graph_cache = _GraphCache()


class GraphService:
    def __init__(self, session: Session) -> None:
        self.s = session
        self.revisions = RevisionStore(session)
        self.symbols = SymbolStore(session)
        self.files = FileStore(session)

    # -- scope ---------------------------------------------------------------------------------

    def revision(self, repository_id: UUID, revision_id: UUID | None) -> RevisionRow:
        return self.revisions.resolve(repository_id, revision_id)

    def graph(self, revision: RevisionRow) -> RevisionGraph:
        cached = graph_cache.get(revision.id) if revision.state != RevisionState.BUILDING else None
        if cached is not None:
            return cached
        graph = load_revision_graph(self.s, revision.id)
        if revision.state != RevisionState.BUILDING:
            graph_cache.put(graph)
        return graph

    def symbol_version(self, revision: RevisionRow, symbol_id: UUID) -> SymbolVersionRow:
        return self.symbols.resolve_in_revision(revision.id, symbol_id)

    def node(self, revision: RevisionRow, symbol_id: UUID) -> GraphNode:
        sv = self.symbol_version(revision, symbol_id)
        graph = self.graph(revision)
        if not graph.has_node(sv.id):
            raise SymbolNotFoundError(f"symbol {symbol_id} not in graph for revision {revision.id}")
        return graph.node(sv.id)

    # -- queries -------------------------------------------------------------------------------

    def dependencies(self, revision: RevisionRow, symbol_id: UUID) -> DependencyReport:
        sv = self.symbol_version(revision, symbol_id)
        graph = self.graph(revision)
        if not graph.has_node(sv.id):
            raise SymbolNotFoundError(f"symbol {symbol_id} not in graph for revision {revision.id}")
        counts = self.reference_status_counts(revision, sv.id)
        unresolved = counts.get(ResolutionStatus.UNRESOLVED.value, 0) + counts.get(ResolutionStatus.AMBIGUOUS.value, 0)
        return dependency_report(graph, sv.id, unresolved_reference_count=unresolved, reference_status_counts=counts)

    def reference_status_counts(self, revision: RevisionRow, symbol_version_id: UUID) -> dict[str, int]:
        return ReferenceStore(self.s).status_counts(revision.id, source_symbol_version_id=symbol_version_id)

    def transitive(
        self,
        revision: RevisionRow,
        symbol_id: UUID,
        *,
        direction: str,
        depth: int,
        edge_types: frozenset[EdgeType] | None = None,
        limit: int = 200,
    ) -> tuple[list[Relationship], bool]:
        sv = self.symbol_version(revision, symbol_id)
        graph = self.graph(revision)
        depth = max(1, min(depth, MAX_DEPTH))
        limit = max(1, min(limit, MAX_LIMIT))
        types = edge_types or DEPENDENCY_EDGE_TYPES
        fn = get_dependents if direction == "INCOMING" else get_dependencies
        return fn(graph, sv.id, depth=depth, edge_types=types, limit=limit)

    def path(self, revision: RevisionRow, source_id: UUID, target_id: UUID) -> list[Relationship] | None:
        src = self.symbol_version(revision, source_id)
        dst = self.symbol_version(revision, target_id)
        return find_dependency_path(self.graph(revision), src.id, dst.id)

    def impact(self, revision: RevisionRow, symbol_id: UUID, *, depth: int = 3, limit: int = 500) -> ImpactResult:
        sv = self.symbol_version(revision, symbol_id)
        graph = self.graph(revision)
        if not graph.has_node(sv.id):
            raise SymbolNotFoundError(f"symbol {symbol_id} not in graph for revision {revision.id}")
        return impact_analysis(
            graph, sv.id, depth=max(1, min(depth, MAX_DEPTH)), edge_types=IMPACT_EDGE_TYPES, limit=min(limit, MAX_LIMIT)
        )

    def architecture(self, revision: RevisionRow) -> ArchitectureMetrics:
        return compute_architecture_metrics(self.graph(revision))

    # -- source --------------------------------------------------------------------------------

    def source(
        self, revision: RevisionRow, symbol_id: UUID, *, context_lines: int = 0
    ) -> tuple[GraphNode, str, int, int]:
        sv = self.symbol_version(revision, symbol_id)
        file = self.files.get(sv.file_id)
        if file is None or file.content is None:
            raise NotFoundError(f"source for symbol {symbol_id} is not stored")
        return self._slice(sv, file, context_lines)

    def _slice(self, sv: SymbolVersionRow, file: FileRow, context_lines: int) -> tuple[GraphNode, str, int, int]:
        lines = file.content.splitlines() if file.content else []
        start = max(1, sv.start_line - context_lines)
        end = min(len(lines), sv.end_line + context_lines)
        text = "\n".join(lines[start - 1 : end])
        return to_graph_node(sv, file.path, file.package), text, start, end
