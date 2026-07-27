"""Cross-file semantic resolvers. Each resolver maps parsed references to declaration targets
with explicit RESOLVED / AMBIGUOUS / UNRESOLVED / EXTERNAL status and provenance."""

from packages.resolvers.base import DerivedEdge, ResolutionOutput, ResolvedReference, SymbolKey

__all__ = ["DerivedEdge", "ResolutionOutput", "ResolvedReference", "SymbolKey"]
