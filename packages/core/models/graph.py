"""Graph-facing domain records exchanged between storage, graph engine, API, and LLM tools."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from packages.core.enums import EdgeType, ResolutionStatus, SymbolKind


class GraphNode(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol_version_id: UUID
    symbol_id: UUID
    name: str
    qualified_name: str
    kind: SymbolKind
    file_path: str
    start_line: int
    end_line: int
    parent_symbol_version_id: UUID | None = None
    package: str | None = None
    signature: str | None = None


class GraphEdge(BaseModel):
    model_config = ConfigDict(frozen=True)

    edge_id: UUID
    source_symbol_version_id: UUID
    target_symbol_version_id: UUID
    edge_type: EdgeType
    resolution_status: ResolutionStatus
    confidence: float | None = None
    reference_id: UUID | None = None
    file_path: str | None = None
    start_line: int | None = None
    end_line: int | None = None


class Relationship(BaseModel):
    """One edge between two nodes, enriched for API/LLM consumption."""

    edge: GraphEdge
    source: GraphNode
    target: GraphNode
    depth: int = 1


class DependencyReport(BaseModel):
    revision_id: UUID
    target: GraphNode
    callers: list[Relationship] = Field(default_factory=list)
    callees: list[Relationship] = Field(default_factory=list)
    dependencies: list[Relationship] = Field(default_factory=list)
    dependents: list[Relationship] = Field(default_factory=list)
    unresolved_reference_count: int = 0  # UNRESOLVED + AMBIGUOUS references from the target
    reference_status_counts: dict[str, int] = Field(default_factory=dict)
