"""Graph tools: callers/callees, dependencies, paths, impact, architecture metrics."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field

from packages.core.enums import EdgeType
from packages.core.models.graph import Relationship
from packages.graph.service import GraphService
from packages.llm.tools.registry import ToolContext, ToolRegistry, ToolSpec


class RelationshipOut(BaseModel):
    edge_id: uuid.UUID
    relationship: EdgeType
    resolution_status: str
    confidence: float | None
    depth: int
    source_symbol_version_id: uuid.UUID
    source: str
    target_symbol_version_id: uuid.UUID
    target: str
    site_file_path: str | None
    site_start_line: int | None
    site_end_line: int | None

    @classmethod
    def from_rel(cls, r: Relationship) -> RelationshipOut:
        return cls(
            edge_id=r.edge.edge_id,
            relationship=r.edge.edge_type,
            resolution_status=r.edge.resolution_status.value,
            confidence=r.edge.confidence,
            depth=r.depth,
            source_symbol_version_id=r.source.symbol_version_id,
            source=r.source.qualified_name,
            target_symbol_version_id=r.target.symbol_version_id,
            target=r.target.qualified_name,
            site_file_path=r.edge.file_path,
            site_start_line=r.edge.start_line,
            site_end_line=r.edge.end_line,
        )


class SymbolRequest(BaseModel):
    symbol_id: uuid.UUID


class RelationshipsResponse(BaseModel):
    target_symbol_version_id: uuid.UUID
    relationships: list[RelationshipOut]
    truncated: bool = False
    reference_status_counts: dict[str, int] = Field(default_factory=dict)


class DependenciesRequest(BaseModel):
    symbol_id: uuid.UUID
    direction: str = Field(default="OUTGOING", pattern="^(OUTGOING|INCOMING)$")
    depth: int = Field(default=1, ge=1, le=4)
    edge_types: list[EdgeType] | None = None
    limit: int = Field(default=100, ge=1, le=300)


class PathRequest(BaseModel):
    source_symbol_id: uuid.UUID
    target_symbol_id: uuid.UUID


class PathResponse(BaseModel):
    found: bool
    path: list[RelationshipOut]


class ImpactRequest(BaseModel):
    symbol_id: uuid.UUID
    depth: int = Field(default=2, ge=1, le=4)
    limit: int = Field(default=200, ge=1, le=500)


class ImpactNodeOut(BaseModel):
    symbol_version_id: uuid.UUID
    qualified_name: str
    kind: str
    file_path: str
    start_line: int
    end_line: int
    depth: int
    via_relationship: EdgeType
    via_edge_id: uuid.UUID


class ImpactResponse(BaseModel):
    target: str
    direct: list[ImpactNodeOut]
    transitive: list[ImpactNodeOut]
    truncated: bool
    edge_types: list[str]


class MetricsRequest(BaseModel):
    top: int = Field(default=15, ge=1, le=100)
    focus_symbol_id: uuid.UUID | None = None


class TypeMetricOut(BaseModel):
    symbol_version_id: uuid.UUID
    qualified_name: str
    package: str
    fan_in: int
    fan_out: int
    pagerank: float
    betweenness: float
    in_cycle: bool


class PackageMetricOut(BaseModel):
    package: str
    type_count: int
    afferent_coupling: int
    efferent_coupling: int
    instability: float | None
    in_cycle: bool


class CycleOut(BaseModel):
    level: str
    members: list[str]


class MetricsResponse(BaseModel):
    algorithm_version: str
    edge_policy: list[str]
    type_count: int
    type_edge_count: int
    package_count: int
    types: list[TypeMetricOut]
    packages: list[PackageMetricOut]
    cycles: list[CycleOut]
    focus: TypeMetricOut | None = None


def get_callers(ctx: ToolContext, req: SymbolRequest) -> RelationshipsResponse:
    report = GraphService(ctx.session).dependencies(ctx.revision, req.symbol_id)
    return RelationshipsResponse(
        target_symbol_version_id=report.target.symbol_version_id,
        relationships=[RelationshipOut.from_rel(r) for r in report.callers],
        reference_status_counts=report.reference_status_counts,
    )


def get_callees(ctx: ToolContext, req: SymbolRequest) -> RelationshipsResponse:
    report = GraphService(ctx.session).dependencies(ctx.revision, req.symbol_id)
    return RelationshipsResponse(
        target_symbol_version_id=report.target.symbol_version_id,
        relationships=[RelationshipOut.from_rel(r) for r in report.callees],
        reference_status_counts=report.reference_status_counts,
    )


def get_dependencies(ctx: ToolContext, req: DependenciesRequest) -> RelationshipsResponse:
    svc = GraphService(ctx.session)
    rels, truncated = svc.transitive(
        ctx.revision,
        req.symbol_id,
        direction=req.direction,
        depth=req.depth,
        edge_types=frozenset(req.edge_types) if req.edge_types else None,
        limit=req.limit,
    )
    report = svc.dependencies(ctx.revision, req.symbol_id)
    return RelationshipsResponse(
        target_symbol_version_id=report.target.symbol_version_id,
        relationships=[RelationshipOut.from_rel(r) for r in rels],
        truncated=truncated,
        reference_status_counts=report.reference_status_counts,
    )


def get_dependents(ctx: ToolContext, req: DependenciesRequest) -> RelationshipsResponse:
    return get_dependencies(ctx, req.model_copy(update={"direction": "INCOMING"}))


def find_dependency_path(ctx: ToolContext, req: PathRequest) -> PathResponse:
    path = GraphService(ctx.session).path(ctx.revision, req.source_symbol_id, req.target_symbol_id)
    return PathResponse(found=path is not None, path=[RelationshipOut.from_rel(r) for r in (path or [])])


def get_impact_analysis(ctx: ToolContext, req: ImpactRequest) -> ImpactResponse:
    result = GraphService(ctx.session).impact(ctx.revision, req.symbol_id, depth=req.depth, limit=req.limit)

    def out(n) -> ImpactNodeOut:  # noqa: ANN001
        return ImpactNodeOut(
            symbol_version_id=n.node.symbol_version_id,
            qualified_name=n.node.qualified_name,
            kind=n.node.kind.value,
            file_path=n.node.file_path,
            start_line=n.node.start_line,
            end_line=n.node.end_line,
            depth=n.depth,
            via_relationship=n.via.edge_type,
            via_edge_id=n.via.edge_id,
        )

    return ImpactResponse(
        target=result.target.qualified_name,
        direct=[out(n) for n in result.direct],
        transitive=[out(n) for n in result.transitive],
        truncated=result.truncated,
        edge_types=result.edge_types,
    )


def get_graph_metrics(ctx: ToolContext, req: MetricsRequest) -> MetricsResponse:
    svc = GraphService(ctx.session)
    m = svc.architecture(ctx.revision)
    types = [TypeMetricOut(**t.__dict__) for t in m.type_metrics]
    focus = None
    if req.focus_symbol_id is not None:
        sv = svc.symbol_version(ctx.revision, req.focus_symbol_id)
        owner = svc.graph(ctx.revision).owning_type(sv.id)
        focus = next((t for t in types if t.symbol_version_id == owner), None)
    return MetricsResponse(
        algorithm_version=m.algorithm_version,
        edge_policy=m.edge_policy,
        type_count=m.type_count,
        type_edge_count=m.type_edge_count,
        package_count=m.package_count,
        types=types[: req.top],
        packages=[PackageMetricOut(**p.__dict__) for p in m.package_metrics],
        cycles=[CycleOut(level=c.level, members=c.members) for c in m.cycles],
        focus=focus,
    )


def register(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            "get_callers",
            "Methods that call the symbol (incoming CALLS).",
            SymbolRequest,
            RelationshipsResponse,
            get_callers,
        )
    )
    registry.register(
        ToolSpec(
            "get_callees",
            "Calls made by the symbol (outgoing CALLS).",
            SymbolRequest,
            RelationshipsResponse,
            get_callees,
        )
    )
    registry.register(
        ToolSpec(
            "get_dependencies",
            "Outgoing dependency relationships, bounded depth.",
            DependenciesRequest,
            RelationshipsResponse,
            get_dependencies,
        )
    )
    registry.register(
        ToolSpec(
            "get_dependents",
            "Incoming dependency relationships, bounded depth.",
            DependenciesRequest,
            RelationshipsResponse,
            get_dependents,
        )
    )
    registry.register(
        ToolSpec(
            "find_dependency_path",
            "Shortest dependency path between two symbols.",
            PathRequest,
            PathResponse,
            find_dependency_path,
        )
    )
    registry.register(
        ToolSpec(
            "get_impact_analysis",
            "Potentially affected symbols (reverse traversal).",
            ImpactRequest,
            ImpactResponse,
            get_impact_analysis,
        )
    )
    registry.register(
        ToolSpec(
            "get_graph_metrics",
            "Fan-in/out, coupling, centrality, cycles.",
            MetricsRequest,
            MetricsResponse,
            get_graph_metrics,
        )
    )
