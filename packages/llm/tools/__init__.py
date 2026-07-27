from __future__ import annotations

from functools import lru_cache

from packages.llm.tools import dependencies, symbols
from packages.llm.tools.registry import ToolContext, ToolRegistry


@lru_cache
def default_registry() -> ToolRegistry:
    registry = ToolRegistry()
    symbols.register(registry)
    dependencies.register(registry)
    _register_optional(registry)
    return registry


def _register_optional(registry: ToolRegistry) -> None:
    """Tools from later phases register themselves if their packages are present."""
    for module_name in ("packages.llm.tools.search", "packages.llm.tools.findings", "packages.llm.tools.git"):
        try:
            module = __import__(module_name, fromlist=["register"])
        except ImportError:
            continue
        module.register(registry)


__all__ = ["ToolContext", "ToolRegistry", "default_registry"]
