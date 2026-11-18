"""Pydantic response/request contracts for the REST API (kept separate from domain models)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field

from packages.core.enums import EdgeType, ResolutionStatus, SymbolKind
from packages.core.models.graph import GraphNode, Relationship
from packages.graph.metrics import ArchitectureMetrics
from packages.graph.queries import ImpactNode, ImpactResult


class ErrorBody(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorBody


class RepositoryCreate(BaseModel):
    name: str | None = Field(default=None, max_length=255)
    url: str | None = Field(default=None, max_length=1024, description="https Git URL")
    branch: str | None = Field(default=None, max_length=255)
    local_path: str | None = Field(
        default=None, max_length=2048, description="dev-only; requires ALLOW_LOCAL_REPOSITORY_PATHS"
    )
    folders: list[str] = Field(default_factory=list, max_length=100)


class FolderLocation(BaseModel):
    folder: str = Field(default="", max_length=2048)
    offset: int = Field(default=0, ge=0)


class CheckoutFolders(FolderLocation):
    local_path: str = Field(min_length=1, max_length=2048)


class PartialRefresh(BaseModel):
    files: list[Annotated[str, Field(min_length=1, max_length=2048)]] = Field(default_factory=list, max_length=100)
    folders: list[Annotated[str, Field(min_length=1, max_length=2048)]] = Field(default_factory=list, max_length=100)


class CheckoutFolderPage(BaseModel):
    folders: list[str]
    next_offset: int | None


class RepositoryOut(BaseModel):
    repository_id: UUID
    name: str
    remote_url: str | None
    default_branch: str | None
    active_revision_id: UUID | None
    is_local: bool = False
    scan_folders: list[str] = Field(default_factory=list)
    created_at: datetime


class RevisionOut(BaseModel):
    revision_id: UUID
    repository_id: UUID
    commit_sha: str | None
    branch_name: str | None
    state: str
    created_at: datetime
    completed_at: datetime | None
    analysis_run_id: UUID | None


class ScanProgressOut(BaseModel):
    elapsed_seconds: float
    processed: int | None
    total: int | None
    unit: str | None
    file_path: str | None
    detail: str | None
    stage_remaining_seconds: float | None


class AnalysisRunOut(BaseModel):
    analysis_run_id: UUID
    repository_id: UUID
    revision_id: UUID | None
    status: str
    stage: str | None
    started_at: datetime | None
    completed_at: datetime | None
    error_code: str | None
    error_message: str | None
    stats: dict | None
    progress: ScanProgressOut | None = None


class ScanQueued(BaseModel):
    analysis_run_id: UUID
    status: str = "QUEUED"


class SymbolSuggestion(BaseModel):
    symbol_id: UUID
    qualified_name: str


class SymbolOut(BaseModel):
    symbol_id: UUID
    symbol_version_id: UUID
    name: str
    qualified_name: str
    signature: str | None
    kind: SymbolKind
    visibility: str | None
    file_path: str
    package: str | None
    start_line: int
    end_line: int
    parent_symbol_version_id: UUID | None

    @classmethod
    def from_node(cls, node: GraphNode, visibility: str | None = None) -> SymbolOut:
        return cls(
            symbol_id=node.symbol_id,
            symbol_version_id=node.symbol_version_id,
            name=node.name,
            qualified_name=node.qualified_name,
            signature=node.signature,
            kind=node.kind,
            visibility=visibility,
            file_path=node.file_path,
            package=node.package,
            start_line=node.start_line,
            end_line=node.end_line,
            parent_symbol_version_id=node.parent_symbol_version_id,
        )


class SymbolPage(BaseModel):
    repository_id: UUID
    revision_id: UUID
    items: list[SymbolOut]
    total: int
    limit: int
    offset: int


class RelationshipOut(BaseModel):
    edge_id: UUID
    edge_type: EdgeType
    resolution_status: ResolutionStatus
    confidence: float | None
    depth: int
    source: SymbolOut
    target: SymbolOut
    site_file_path: str | None
    site_start_line: int | None
    site_end_line: int | None

    @classmethod
    def from_relationship(cls, rel: Relationship) -> RelationshipOut:
        return cls(
            edge_id=rel.edge.edge_id,
            edge_type=rel.edge.edge_type,
            resolution_status=rel.edge.resolution_status,
            confidence=rel.edge.confidence,
            depth=rel.depth,
            source=SymbolOut.from_node(rel.source),
            target=SymbolOut.from_node(rel.target),
            site_file_path=rel.edge.file_path,
            site_start_line=rel.edge.start_line,
            site_end_line=rel.edge.end_line,
        )


class DependencyResponse(BaseModel):
    repository_id: UUID
    revision_id: UUID
    commit_sha: str | None
    target: SymbolOut
    callers: list[RelationshipOut]
    callees: list[RelationshipOut]
    dependencies: list[RelationshipOut]
    dependents: list[RelationshipOut]
    unresolved_reference_count: int
    reference_status_counts: dict[str, int]
    edge_policy: dict[str, list[str]]


class TransitiveResponse(BaseModel):
    repository_id: UUID
    revision_id: UUID
    target: SymbolOut
    direction: str
    depth: int
    relationships: list[RelationshipOut]
    truncated: bool
    focus_reference_status_counts: dict[str, int] | None = None


class PathResponse(BaseModel):
    repository_id: UUID
    revision_id: UUID
    source: SymbolOut
    target: SymbolOut
    found: bool
    path: list[RelationshipOut]


class SourceResponse(BaseModel):
    repository_id: UUID
    revision_id: UUID
    symbol: SymbolOut
    file_path: str
    start_line: int
    end_line: int
    content: str


class ImpactNodeOut(BaseModel):
    symbol: SymbolOut
    depth: int
    via_edge_type: EdgeType
    via_edge_id: UUID
    path_symbol_version_ids: list[UUID]

    @classmethod
    def from_impact(cls, n: ImpactNode) -> ImpactNodeOut:
        return cls(
            symbol=SymbolOut.from_node(n.node),
            depth=n.depth,
            via_edge_type=n.via.edge_type,
            via_edge_id=n.via.edge_id,
            path_symbol_version_ids=n.path,
        )


class ImpactResponse(BaseModel):
    repository_id: UUID
    revision_id: UUID
    target: SymbolOut
    depth: int
    edge_types: list[str]
    direct: list[ImpactNodeOut]
    transitive: list[ImpactNodeOut]
    truncated: bool
    disclaimer: str = (
        "Static dependency impact: a potentially affected set under the stated edge policy, "
        "not a guarantee of runtime breakage. Unresolved/external references are not included."
    )

    @classmethod
    def from_result(cls, repository_id: UUID, revision_id: UUID, r: ImpactResult) -> ImpactResponse:
        return cls(
            repository_id=repository_id,
            revision_id=revision_id,
            target=SymbolOut.from_node(r.target),
            depth=r.depth,
            edge_types=r.edge_types,
            direct=[ImpactNodeOut.from_impact(n) for n in r.direct],
            transitive=[ImpactNodeOut.from_impact(n) for n in r.transitive],
            truncated=r.truncated,
        )


class TypeMetricsOut(BaseModel):
    symbol_version_id: UUID
    qualified_name: str
    package: str
    fan_in: int
    fan_out: int
    pagerank: float
    betweenness: float
    in_cycle: bool


class PackageMetricsOut(BaseModel):
    package: str
    type_count: int
    afferent_coupling: int
    efferent_coupling: int
    instability: float | None
    in_cycle: bool


class CycleOut(BaseModel):
    level: str
    members: list[str]
    member_ids: list[UUID]


class ArchitectureResponse(BaseModel):
    repository_id: UUID
    revision_id: UUID
    algorithm_version: str
    edge_policy: list[str]
    definitions: dict[str, str]
    type_count: int
    type_edge_count: int
    package_count: int
    package_edge_count: int
    types: list[TypeMetricsOut]
    packages: list[PackageMetricsOut]
    cycles: list[CycleOut]

    @classmethod
    def from_metrics(
        cls, repository_id: UUID, revision_id: UUID, m: ArchitectureMetrics, *, top: int | None = None
    ) -> ArchitectureResponse:
        types = m.type_metrics if top is None else m.type_metrics[:top]
        return cls(
            repository_id=repository_id,
            revision_id=revision_id,
            algorithm_version=m.algorithm_version,
            edge_policy=m.edge_policy,
            definitions=METRIC_DEFINITIONS,
            type_count=m.type_count,
            type_edge_count=m.type_edge_count,
            package_count=m.package_count,
            package_edge_count=m.package_edge_count,
            types=[TypeMetricsOut(**t.__dict__) for t in types],
            packages=[PackageMetricsOut(**p.__dict__) for p in m.package_metrics],
            cycles=[CycleOut(**c.__dict__) for c in m.cycles],
        )


METRIC_DEFINITIONS: dict[str, str] = {
    "fan_in": "Distinct top-level types with a dependency edge into this type.",
    "fan_out": "Distinct top-level types this type has a dependency edge to.",
    "pagerank": "NetworkX PageRank on the type-level dependency graph (default damping 0.85).",
    "betweenness": "NetworkX betweenness centrality on the type-level dependency graph (normalized).",
    "afferent_coupling": "Ca: number of types outside the package depending on types inside it.",
    "efferent_coupling": "Ce: number of types inside the package depending on types outside it.",
    "instability": "I = Ce / (Ca + Ce); null when Ca + Ce = 0.",
    "in_cycle": "Member of a strongly connected component of size > 1.",
    "edge_policy": "Dependency edges counted: CALLS, USES, IMPORTS, EXTENDS, IMPLEMENTS (resolved only).",
}
