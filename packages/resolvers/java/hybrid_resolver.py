"""Selects JavaParser Symbol Solver when available and merges its results with lexical facts."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

from packages.core.enums import EdgeType, ResolutionStatus, SymbolKind
from packages.core.models.ccim import ParsedFile, ParsedSymbol
from packages.resolvers.base import ResolutionOutput, ResolvedReference, SymbolKey
from packages.resolvers.java.resolver import JavaResolver
from packages.resolvers.java.worker_adapter import (
    JavaParserWorker,
    JavaResolverError,
    JavaResolverUnavailableError,
)

RESOLVER_NAME = "java-hybrid-resolver"
RESOLVER_VERSION = "2"
_TYPE_KINDS = {SymbolKind.CLASS, SymbolKind.INTERFACE, SymbolKind.ENUM}
_CALLABLE_KINDS = {SymbolKind.METHOD, SymbolKind.CONSTRUCTOR}
_GENERIC_RE = re.compile(r"<.*>")


class JavaSemanticResolver:
    """Use JavaParser Symbol Solver for calls, retaining lexical results when it abstains.

    `auto` falls back to the existing resolver if the worker is absent or fails. `javaparser`
    mode is strict. Neither resolver executes analyzed source or build scripts.
    """

    name = RESOLVER_NAME
    version = RESOLVER_VERSION

    def __init__(
        self,
        *,
        mode: str = "auto",
        jar_path: Path | None = None,
        timeout_seconds: float = 120.0,
        max_files: int = 5_000,
        max_source_bytes: int = 134_217_728,
    ) -> None:
        if mode not in {"auto", "lexical", "javaparser"}:
            raise ValueError(f"unsupported Java resolver mode: {mode}")
        self.mode = mode
        self.jar_path = jar_path or Path("packages/resolvers/java/worker/target/codegraph-java-resolver.jar")
        self.timeout_seconds = timeout_seconds
        self.max_files = max_files
        self.max_source_bytes = max_source_bytes
        self.lexical = JavaResolver()

    def resolve(self, files: list[ParsedFile], *, sources: dict[str, str] | None = None) -> ResolutionOutput:
        lexical = self.lexical.resolve(files)
        if self.mode == "lexical":
            return lexical
        try:
            worker_results = JavaParserWorker(
                self.jar_path,
                timeout_seconds=self.timeout_seconds,
                max_files=self.max_files,
                max_source_bytes=self.max_source_bytes,
            ).resolve(files, sources or {})
        except (JavaResolverUnavailableError, JavaResolverError) as exc:
            if self.mode == "javaparser":
                raise
            lexical.warnings.append(f"JavaParser worker unavailable; lexical fallback used ({type(exc).__name__})")
            return lexical

        by_reference = {(r.file_path, r.reference_index): r for r in lexical.references}
        parsed_index = _ParsedIndex(files)
        applied = 0
        for worker_result in worker_results:
            if worker_result.status is not ResolutionStatus.RESOLVED:
                continue
            status, target, candidates = parsed_index.map_target(worker_result)
            if status is ResolutionStatus.RESOLVED and target is not None:
                resolved = ResolvedReference(
                    file_path=worker_result.file_path,
                    reference_index=worker_result.reference_index,
                    status=ResolutionStatus.RESOLVED,
                    target=target,
                    edge_type=EdgeType.CALLS,
                    confidence=worker_result.confidence or 1.0,
                    evidence={**worker_result.evidence, "strategy": "javaparser-symbol-solver"},
                )
            else:
                resolved = ResolvedReference(
                    file_path=worker_result.file_path,
                    reference_index=worker_result.reference_index,
                    status=status,
                    confidence=worker_result.confidence,
                    candidates=candidates,
                    evidence={**worker_result.evidence, "strategy": "javaparser-symbol-solver"},
                )
            by_reference[(resolved.file_path, resolved.reference_index)] = resolved
            applied += 1

        return ResolutionOutput(
            resolver_name=self.name,
            resolver_version=self.version,
            references=[by_reference[(r.file_path, r.reference_index)] for r in lexical.references],
            derived_edges=lexical.derived_edges,
            warnings=lexical.warnings,
            semantic_calls_reported=len(worker_results),
            semantic_calls_applied=applied,
        )


class _ParsedIndex:
    def __init__(self, files: list[ParsedFile]) -> None:
        self.callables: dict[tuple[str, str, int], list[tuple[SymbolKey, ParsedSymbol]]] = defaultdict(list)
        self.type_names: set[str] = set()
        for file in files:
            by_local = {symbol.local_id: symbol for symbol in file.symbols}
            types = {symbol.local_id: symbol.qualified_name for symbol in file.symbols if symbol.kind in _TYPE_KINDS}
            self.type_names.update(types.values())
            for symbol in file.symbols:
                if symbol.kind not in _CALLABLE_KINDS:
                    continue
                owner = self._owner(symbol, by_local, types)
                if owner:
                    key = (file.path, symbol.local_id)
                    self.callables[(owner, symbol.name, len(symbol.parameter_types or []))].append((key, symbol))

    @staticmethod
    def _owner(
        symbol: ParsedSymbol,
        by_local: dict[str, ParsedSymbol],
        types: dict[str, str],
    ) -> str | None:
        current = symbol
        while current.parent_local_id is not None:
            owner = types.get(current.parent_local_id)
            if owner:
                return owner
            parent = by_local.get(current.parent_local_id)
            if parent is None:
                return None
            current = parent
        return None

    def map_target(self, result: ResolvedReference) -> tuple[ResolutionStatus, SymbolKey | None, tuple[SymbolKey, ...]]:
        owner = str(result.evidence.get("worker_target_owner") or "")
        member = str(result.evidence.get("worker_member_name") or "")
        raw_params = result.evidence.get("worker_parameter_types", [])
        params = [str(p) for p in raw_params] if isinstance(raw_params, list) else []
        kind = SymbolKind.CONSTRUCTOR if member == "<init>" else SymbolKind.METHOD
        name = owner.rsplit(".", 1)[-1] if kind is SymbolKind.CONSTRUCTOR else member
        candidates = [
            (key, symbol) for key, symbol in self.callables.get((owner, name, len(params)), []) if symbol.kind is kind
        ]
        exact = [
            (key, symbol) for key, symbol in candidates if _same_parameter_types(symbol.parameter_types or [], params)
        ]
        if len(exact) == 1:
            return ResolutionStatus.RESOLVED, exact[0][0], ()
        if len(exact) > 1:
            return ResolutionStatus.AMBIGUOUS, None, tuple(key for key, _ in exact)
        if len(candidates) == 1:
            return ResolutionStatus.RESOLVED, candidates[0][0], ()
        if candidates:
            return ResolutionStatus.AMBIGUOUS, None, tuple(key for key, _ in candidates)
        if owner not in self.type_names:
            return ResolutionStatus.EXTERNAL, None, ()
        return ResolutionStatus.UNRESOLVED, None, ()


def _normalize_type(value: str) -> str:
    value = _GENERIC_RE.sub("", value).replace("...", "[]").replace("$", ".").replace(" ", "")
    dimensions = "[]" * ((len(value) - len(value.rstrip("[]"))) // 2)
    base = value[: len(value) - len(dimensions)] if dimensions else value
    return base.rsplit(".", 1)[-1] + dimensions


def _same_parameter_types(source_types: list[str], resolved_types: list[str]) -> bool:
    return len(source_types) == len(resolved_types) and all(
        _normalize_type(source) == _normalize_type(resolved)
        for source, resolved in zip(source_types, resolved_types, strict=True)
    )
