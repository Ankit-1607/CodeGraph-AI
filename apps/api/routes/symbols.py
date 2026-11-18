from __future__ import annotations

import uuid

from fastapi import APIRouter, Query

from apps.api.dependencies import SessionDep
from apps.api.schemas import (
    DependencyResponse,
    ImpactResponse,
    PathResponse,
    RelationshipOut,
    SourceResponse,
    SymbolOut,
    SymbolPage,
    SymbolSuggestion,
    TransitiveResponse,
)
from packages.core.enums import EdgeType, SymbolKind
from packages.graph.builder import DEPENDENCY_EDGE_TYPES
from packages.graph.service import GraphService
from packages.storage.repositories.core import FileStore, SymbolStore, to_graph_node

router = APIRouter(tags=["symbols"])


@router.get("/repositories/{repository_id}/symbols", response_model=SymbolPage)
def list_symbols(
    repository_id: uuid.UUID,
    session: SessionDep,
    revision_id: uuid.UUID | None = None,
    q: str | None = Query(default=None, max_length=256),
    kind: list[SymbolKind] | None = Query(default=None),
    file_path: str | None = Query(default=None, max_length=2048),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> SymbolPage:
    svc = GraphService(session)
    revision = svc.revision(repository_id, revision_id)
    rows, total = SymbolStore(session).search(
        revision.id, query=q, kinds=kind, file_path=file_path, limit=limit, offset=offset
    )
    files = FileStore(session)
    paths, packages = files.path_map(revision.id), files.package_map(revision.id)
    items = [
        SymbolOut.from_node(to_graph_node(r, paths.get(r.file_id, ""), packages.get(r.file_id)), r.visibility)
        for r in rows
    ]
    return SymbolPage(
        repository_id=repository_id, revision_id=revision.id, items=items, total=total, limit=limit, offset=offset
    )


@router.get("/repositories/{repository_id}/symbols/suggestions", response_model=list[SymbolSuggestion])
def suggest_symbols(
    repository_id: uuid.UUID,
    session: SessionDep,
    revision_id: uuid.UUID | None = None,
    q: str | None = Query(default=None, max_length=256),
) -> list[SymbolSuggestion]:
    revision = GraphService(session).revision(repository_id, revision_id)
    rows = SymbolStore(session).suggest(revision.id, q.strip() if q else None)
    return [SymbolSuggestion(symbol_id=row.symbol_id, qualified_name=row.qualified_name) for row in rows]


@router.get("/repositories/{repository_id}/symbols/{symbol_id}", response_model=SymbolOut)
def get_symbol(
    repository_id: uuid.UUID, symbol_id: uuid.UUID, session: SessionDep, revision_id: uuid.UUID | None = None
) -> SymbolOut:
    svc = GraphService(session)
    revision = svc.revision(repository_id, revision_id)
    sv = svc.symbol_version(revision, symbol_id)
    return SymbolOut.from_node(svc.node(revision, symbol_id), sv.visibility)


@router.get("/repositories/{repository_id}/symbols/{symbol_id}/source", response_model=SourceResponse)
def get_symbol_source(
    repository_id: uuid.UUID,
    symbol_id: uuid.UUID,
    session: SessionDep,
    revision_id: uuid.UUID | None = None,
    context_lines: int = Query(default=0, ge=0, le=50),
) -> SourceResponse:
    svc = GraphService(session)
    revision = svc.revision(repository_id, revision_id)
    node, text, start, end = svc.source(revision, symbol_id, context_lines=context_lines)
    return SourceResponse(
        repository_id=repository_id,
        revision_id=revision.id,
        symbol=SymbolOut.from_node(node),
        file_path=node.file_path,
        start_line=start,
        end_line=end,
        content=text,
    )


@router.get("/repositories/{repository_id}/symbols/{symbol_id}/dependencies", response_model=DependencyResponse)
def get_symbol_dependencies(
    repository_id: uuid.UUID, symbol_id: uuid.UUID, session: SessionDep, revision_id: uuid.UUID | None = None
) -> DependencyResponse:
    svc = GraphService(session)
    revision = svc.revision(repository_id, revision_id)
    report = svc.dependencies(revision, symbol_id)
    return DependencyResponse(
        repository_id=repository_id,
        revision_id=revision.id,
        commit_sha=revision.commit_sha,
        target=SymbolOut.from_node(report.target),
        callers=[RelationshipOut.from_relationship(r) for r in report.callers],
        callees=[RelationshipOut.from_relationship(r) for r in report.callees],
        dependencies=[RelationshipOut.from_relationship(r) for r in report.dependencies],
        dependents=[RelationshipOut.from_relationship(r) for r in report.dependents],
        unresolved_reference_count=report.unresolved_reference_count,
        reference_status_counts=report.reference_status_counts,
        edge_policy={
            "callers_callees": [EdgeType.CALLS.value],
            "dependencies_dependents": sorted(t.value for t in DEPENDENCY_EDGE_TYPES),
        },
    )


@router.get("/repositories/{repository_id}/symbols/{symbol_id}/transitive", response_model=TransitiveResponse)
def get_transitive(
    repository_id: uuid.UUID,
    symbol_id: uuid.UUID,
    session: SessionDep,
    revision_id: uuid.UUID | None = None,
    direction: str = Query(default="OUTGOING", pattern="^(OUTGOING|INCOMING)$"),
    depth: int = Query(default=2, ge=1, le=6),
    edge_types: list[EdgeType] | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    include_focus_coverage: bool = False,
) -> TransitiveResponse:
    svc = GraphService(session)
    revision = svc.revision(repository_id, revision_id)
    rels, truncated = svc.transitive(
        revision,
        symbol_id,
        direction=direction,
        depth=depth,
        edge_types=frozenset(edge_types) if edge_types else None,
        limit=limit,
    )
    target = svc.node(revision, symbol_id)
    return TransitiveResponse(
        repository_id=repository_id,
        revision_id=revision.id,
        target=SymbolOut.from_node(target),
        direction=direction,
        depth=depth,
        relationships=[RelationshipOut.from_relationship(r) for r in rels],
        truncated=truncated,
        focus_reference_status_counts=(
            svc.reference_status_counts(revision, target.symbol_version_id) if include_focus_coverage else None
        ),
    )


@router.get("/repositories/{repository_id}/symbols/{symbol_id}/path", response_model=PathResponse)
def get_path(
    repository_id: uuid.UUID,
    symbol_id: uuid.UUID,
    session: SessionDep,
    to: uuid.UUID,
    revision_id: uuid.UUID | None = None,
) -> PathResponse:
    svc = GraphService(session)
    revision = svc.revision(repository_id, revision_id)
    path = svc.path(revision, symbol_id, to)
    return PathResponse(
        repository_id=repository_id,
        revision_id=revision.id,
        source=SymbolOut.from_node(svc.node(revision, symbol_id)),
        target=SymbolOut.from_node(svc.node(revision, to)),
        found=path is not None,
        path=[RelationshipOut.from_relationship(r) for r in (path or [])],
    )


@router.get("/repositories/{repository_id}/symbols/{symbol_id}/impact", response_model=ImpactResponse)
def get_impact(
    repository_id: uuid.UUID,
    symbol_id: uuid.UUID,
    session: SessionDep,
    revision_id: uuid.UUID | None = None,
    depth: int = Query(default=3, ge=1, le=6),
    limit: int = Query(default=500, ge=1, le=500),
) -> ImpactResponse:
    svc = GraphService(session)
    revision = svc.revision(repository_id, revision_id)
    return ImpactResponse.from_result(
        repository_id, revision.id, svc.impact(revision, symbol_id, depth=depth, limit=limit)
    )
