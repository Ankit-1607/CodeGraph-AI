"""Resolve exact parser-provided binding keys, never global simple-name guesses."""

from collections import defaultdict
from collections.abc import Iterator
from pathlib import PurePosixPath

from packages.core.enums import EdgeType, Language, ReferenceKind, ResolutionStatus, SymbolKind
from packages.core.models.ccim import ParsedFile
from packages.resolvers.base import ResolutionOutput, ResolvedReference, SymbolKey

_EDGES = {
    ReferenceKind.CALL: EdgeType.CALLS,
    ReferenceKind.IMPORT: EdgeType.IMPORTS,
    ReferenceKind.EXTENDS: EdgeType.EXTENDS,
}
_CALLABLE = {SymbolKind.FUNCTION, SymbolKind.METHOD, SymbolKind.CLASS, SymbolKind.CONSTRUCTOR}
_SCRIPT_SUFFIXES = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".mts", ".cjs", ".cts")


def _script_module(target: str, paths: set[str]) -> str | None:
    if target in paths:
        return target
    suffix = PurePosixPath(target).suffix
    replacements = {".js": (".ts", ".tsx"), ".mjs": (".mts",), ".cjs": (".cts",)}
    if not suffix:
        options = [name for ext in _SCRIPT_SUFFIXES for name in (target + ext, f"{target}/index{ext}")]
    elif suffix in replacements:
        options = [target[: -len(suffix)] + ext for ext in replacements[suffix]]
    else:
        return None
    matches = [path for path in options if path in paths]
    return matches[0] if len(matches) == 1 else None


def _group(language: Language) -> str:
    if language in {Language.C, Language.CPP}:
        return "NATIVE"
    return "PYTHON" if language is Language.PYTHON else "ECMASCRIPT"


class BindingIndex:
    def __init__(self) -> None:
        self.declarations: dict[tuple[str, str], list[tuple[SymbolKey, SymbolKind]]] = defaultdict(list)
        self.script_paths: set[str] = set()

    def add(self, file: ParsedFile) -> None:
        group = _group(file.language)
        if group == "ECMASCRIPT":
            self.script_paths.add(file.path)
        for symbol in file.symbols:
            key = symbol.metadata.get("binding")
            if file.language is Language.PYTHON:
                key = symbol.qualified_name if symbol.metadata.get("bindable", True) else None
            if isinstance(key, str):
                self.declarations[group, key].append(((file.path, symbol.local_id), symbol.kind))
            export = symbol.metadata.get("export_binding")
            if group == "ECMASCRIPT" and isinstance(export, str):
                self.declarations[group, export].append(((file.path, symbol.local_id), symbol.kind))

    def references(self, file: ParsedFile) -> Iterator[ResolvedReference]:
        group = _group(file.language)
        for i, ref in enumerate(file.references):
            target = ref.metadata.get("target")
            module, export = ref.metadata.get("module"), ref.metadata.get("export")
            if group == "ECMASCRIPT" and isinstance(module, str) and isinstance(export, str):
                path = _script_module(module, self.script_paths)
                target = f"{path}:{export}" if path is not None else None
            candidates = (
                tuple(
                    key
                    for key, kind in self.declarations.get((group, target), ())
                    if (ref.reference_kind is not ReferenceKind.CALL or kind in _CALLABLE)
                    and (ref.reference_kind is not ReferenceKind.EXTENDS or kind is SymbolKind.CLASS)
                )
                if isinstance(target, str)
                else ()
            )
            status = ResolutionStatus.UNRESOLVED
            if len(candidates) == 1:
                status = ResolutionStatus.RESOLVED
            elif candidates:
                status = ResolutionStatus.AMBIGUOUS
            yield ResolvedReference(
                file.path,
                i,
                status,
                candidates[0] if status is ResolutionStatus.RESOLVED else None,
                _EDGES.get(ref.reference_kind),
                candidates=candidates if len(candidates) > 1 else (),
                evidence={"strategy": group.lower()},
            )


def resolve_bindings(files: list[ParsedFile]) -> ResolutionOutput:
    index = BindingIndex()
    for file in files:
        index.add(file)
    return ResolutionOutput("static-bindings", "1", [ref for file in files for ref in index.references(file)], [])
