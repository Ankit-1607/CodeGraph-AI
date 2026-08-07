from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from packages.core.enums import EdgeType, ResolutionStatus
from packages.core.models.ccim import ParsedFile

SymbolKey = tuple[str, str]  # (file path, local_id)


@dataclass(frozen=True)
class ResolvedReference:
    file_path: str
    reference_index: int  # index into ParsedFile.references
    status: ResolutionStatus
    target: SymbolKey | None = None
    edge_type: EdgeType | None = None
    confidence: float | None = None
    candidates: tuple[SymbolKey, ...] = ()
    evidence: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class DerivedEdge:
    """Edge not tied to a single reference site (e.g. OVERRIDES)."""

    source: SymbolKey
    target: SymbolKey
    edge_type: EdgeType
    confidence: float | None = None
    evidence: dict[str, object] = field(default_factory=dict)


@dataclass
class ResolutionOutput:
    resolver_name: str
    resolver_version: str
    references: list[ResolvedReference]
    derived_edges: list[DerivedEdge]
    warnings: list[str] = field(default_factory=list)
    semantic_calls_reported: int = 0
    semantic_calls_applied: int = 0

    def status_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for ref in self.references:
            counts[ref.status.value] = counts.get(ref.status.value, 0) + 1
        return counts


class SemanticResolver(Protocol):
    name: str
    version: str

    def resolve(
        self,
        files: list[ParsedFile],
        *,
        sources: dict[str, str] | None = None,
    ) -> ResolutionOutput: ...
