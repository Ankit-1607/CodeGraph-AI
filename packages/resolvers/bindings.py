"""Resolve exact parser-provided binding keys, never global simple-name guesses."""

from collections import defaultdict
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


def resolve_bindings(files: list[ParsedFile]) -> ResolutionOutput:
    declarations: dict[tuple[str, str], list[tuple[SymbolKey, SymbolKind]]] = defaultdict(list)
    script_paths = {file.path for file in files if file.language in {Language.JAVASCRIPT, Language.TYPESCRIPT}}
    for file in files:
        for symbol in file.symbols:
            group = file.language.value
            key = symbol.metadata.get("binding")
            if file.language is Language.PYTHON:
                key = symbol.qualified_name if symbol.metadata.get("bindable", True) else None
            elif file.language in {Language.C, Language.CPP}:
                group = "NATIVE"
            else:
                group = "ECMASCRIPT"
            if isinstance(key, str):
                declarations[group, key].append(((file.path, symbol.local_id), symbol.kind))
            export = symbol.metadata.get("export_binding")
            if group == "ECMASCRIPT" and isinstance(export, str):
                declarations[group, export].append(((file.path, symbol.local_id), symbol.kind))

    references = []
    for file in files:
        group = (
            "NATIVE"
            if file.language in {Language.C, Language.CPP}
            else file.language.value
            if file.language is Language.PYTHON
            else "ECMASCRIPT"
        )
        for i, ref in enumerate(file.references):
            target = ref.metadata.get("target")
            module, export = ref.metadata.get("module"), ref.metadata.get("export")
            if group == "ECMASCRIPT" and isinstance(module, str) and isinstance(export, str):
                path = _script_module(module, script_paths)
                target = f"{path}:{export}" if path is not None else None
            candidates = (
                tuple(
                    key
                    for key, kind in declarations.get((group, target), ())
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
            references.append(
                ResolvedReference(
                    file.path,
                    i,
                    status,
                    candidates[0] if status is ResolutionStatus.RESOLVED else None,
                    _EDGES.get(ref.reference_kind),
                    candidates=candidates if len(candidates) > 1 else (),
                    evidence={"strategy": group.lower()},
                )
            )
    return ResolutionOutput("static-bindings", "1", references, [])
