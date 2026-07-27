"""Canonical Code Intelligence Model (CCIM) — language-neutral domain models.

Parser output (`ParsedFile`) is the contract between language parsers and the rest of
the platform. Nothing here depends on Tree-sitter, SQLAlchemy, or FastAPI.
"""

from packages.core.models.ccim import (
    ParsedFile,
    ParseDiagnostic,
    ParsedReference,
    ParsedSymbol,
    SourceLocation,
)
from packages.core.models.graph import (
    DependencyReport,
    GraphEdge,
    GraphNode,
    Relationship,
)

__all__ = [
    "DependencyReport",
    "GraphEdge",
    "GraphNode",
    "ParseDiagnostic",
    "ParsedFile",
    "ParsedReference",
    "ParsedSymbol",
    "Relationship",
    "SourceLocation",
]
