"""Clang AST extraction over staged indexed text, without executing build commands."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path

from clang.cindex import (
    CompilationDatabase,
    CompilationDatabaseError,
    Cursor,
    CursorKind,
    Diagnostic,
    Index,
    LinkageKind,
    TranslationUnit,
    TranslationUnitLoadError,
)

from packages.core.enums import Language, ParseStatus, ReferenceKind, SymbolKind
from packages.core.models.ccim import ParsedFile, ParseDiagnostic, ParsedReference, ParsedSymbol, SourceLocation

_KINDS = {
    CursorKind.FUNCTION_DECL: SymbolKind.FUNCTION,
    CursorKind.FUNCTION_TEMPLATE: SymbolKind.FUNCTION,
    CursorKind.CXX_METHOD: SymbolKind.METHOD,
    CursorKind.CONSTRUCTOR: SymbolKind.CONSTRUCTOR,
    CursorKind.STRUCT_DECL: SymbolKind.CLASS,
    CursorKind.CLASS_DECL: SymbolKind.CLASS,
    CursorKind.CLASS_TEMPLATE: SymbolKind.CLASS,
    CursorKind.UNION_DECL: SymbolKind.CLASS,
    CursorKind.ENUM_DECL: SymbolKind.ENUM,
    CursorKind.NAMESPACE: SymbolKind.MODULE,
}


def _inside(path: Path, root: Path) -> str | None:
    try:
        return path.resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return None


def _options(args: list[str], directory: Path, root: Path, stage: Path, source: str) -> tuple[str, ...] | None:
    """Only forward flags that cannot load plugins, execute programs or read response files."""
    result = []
    it = iter(args[1:])
    for arg in it:
        if arg in {"-c", "/c", "-g", "-pipe", "/nologo", "/showIncludes"} or re.fullmatch(r"-O[0-3sgz]?", arg):
            continue
        if arg in {"--driver-mode=gcc", "--driver-mode=g++", "--driver-mode=cl"}:
            continue
        if arg in {"-o", "-MF", "-MT", "-MQ"}:
            next(it, None)
            continue
        if arg in {"-MD", "-MMD", "-MP"} or arg.startswith(("/Fo", "/Fd")):
            continue
        if re.fullmatch(r"-std=[a-zA-Z0-9+]+", arg):
            result.append(arg)
            continue
        if re.fullmatch(r"/std:c(?:11|17|\+\+(?:14|17|20))", arg):
            result.append(f"-std={arg[5:]}")
            continue
        if arg.startswith("-W") and re.fullmatch(r"-W[a-zA-Z0-9_=-]+", arg) and not arg.startswith("-Wp"):
            continue
        flag = next(
            (
                prefix
                for prefix in ("-isystem", "-iquote", "-I", "/I", "-D", "/D", "-U", "/U")
                if arg.startswith(prefix)
            ),
            None,
        )
        if flag:
            value = arg[len(flag) :] or next(it, None)
            if value is None:
                return None
            if flag in {"-D", "/D", "-U", "/U"}:
                if not re.fullmatch(r"[A-Za-z_]\w*(?:=[^\r\n\x00]*)?", value):
                    return None
                result.append(f"-{flag[-1]}{value}")
            else:
                relative = _inside(directory / value, root)
                if relative is None:
                    return None
                result.extend(("-I" if flag == "/I" else flag, str(stage / relative)))
            continue
        if arg.startswith("@") or _inside(directory / arg, root) != source:
            return None
    return tuple(result)


def _commands(root: Path, stage: Path, files: set[str]) -> tuple[dict[str, tuple[str, ...]], list[str]]:
    found = next(
        (
            path for folder in (root, root / "build")
            if _inside(path := folder / "compile_commands.json", root) is not None and path.is_file()
        ),
        None,
    )
    if found is None:
        return {}, ["No compile_commands.json in the repository root or build folder."]
    warnings: list[str] = []
    configurations: dict[str, set[tuple[str, ...] | None]] = {}
    try:
        entries = json.loads(found.read_text(encoding="utf-8-sig"))
        if not isinstance(entries, list):
            return {}, ["compile_commands.json is not an array; compiler configuration was not used."]
        filtered = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            directory, filename = entry.get("directory"), entry.get("file")
            if not isinstance(directory, str) or not isinstance(filename, str):
                continue
            if "\0" in directory or "\0" in filename:
                continue
            directory = found.parent / directory
            path = _inside(directory / filename, root)
            if path is None or path not in files:
                continue
            args, command = entry.get("arguments"), entry.get("command")
            safe_entry = {"directory": str(directory), "file": str(directory / filename)}
            # Clang expands response files when it reads the database, before it parses the AST.
            if isinstance(args, list) and args and all(
                isinstance(arg, str) and not arg.startswith("@") and "\0" not in arg for arg in args
            ):
                filtered.append({**safe_entry, "arguments": args})
            elif args is None and isinstance(command, str) and command and "@" not in command and "\0" not in command:
                filtered.append({**safe_entry, "command": command})
            else:
                configurations.setdefault(path, set()).add(None)
        if filtered:
            local_db = stage.parent / "compile_commands.json"
            local_db.write_text(json.dumps(filtered), encoding="utf-8")
            commands = CompilationDatabase.fromDirectory(str(local_db.parent)).getAllCompileCommands()
        else:
            commands = ()
    except (OSError, ValueError, CompilationDatabaseError):
        return {}, ["Could not read compile_commands.json; compiler configuration was not used."]
    for command in commands or ():
        directory = Path(command.directory)
        path = _inside(directory / command.filename, root)
        if path is not None and path in files:
            configurations.setdefault(path, set()).add(_options(list(command.arguments), directory, root, stage, path))
    result = {
        path: opts
        for path, values in configurations.items()
        if len(values) == 1 and (opts := next(iter(values))) is not None
    }
    if len(result) != len(configurations):
        warnings.append(
            f"{len(configurations) - len(result)} native files had conflicting or unsupported compile flags."
        )
    return result, warnings


def _location(cursor: Cursor) -> SourceLocation:
    start, end = cursor.extent.start, cursor.extent.end
    return SourceLocation(
        start_line=max(1, start.line),
        end_line=max(1, end.line),
        start_column=max(0, start.column - 1),
        end_column=max(0, end.column - 1),
    )


def _cursor_path(cursor: Cursor, stage: Path) -> str | None:
    file = cursor.location.file
    return _inside(Path(file.name), stage) if file else None


def _binding(cursor: Cursor, path: str) -> str:
    usr = cursor.get_usr()
    return f"{path}:{usr}" if cursor.linkage in {LinkageKind.INTERNAL, LinkageKind.NO_LINKAGE} else usr


def _parse(
    index: Index,
    stage: Path,
    path: str,
    language: Language,
    text: str,
    options: tuple[str, ...] | None,
    paths: set[str],
    overlay: Path,
) -> ParsedFile:
    lines = len(text.splitlines())
    result = ParsedFile(
        path=path,
        language=language,
        line_count=lines,
        parse_status=ParseStatus.SUCCESS,
        parser_name="libclang",
        parser_version="18",
    )
    mode = "c++" if language is Language.CPP else "c"
    try:
        unit = index.parse(
            str(stage / path),
            args=[
                "-x",
                mode,
                "-nostdinc",
                "-ivfsoverlay",
                str(overlay),
                *(options or ()),
            ],
            options=TranslationUnit.PARSE_DETAILED_PROCESSING_RECORD,
        )
    except TranslationUnitLoadError:
        result.parse_status = ParseStatus.FAILED
        result.diagnostics.append(ParseDiagnostic(message="Clang could not parse the translation unit."))
        return result
    errors = sum(d.severity >= Diagnostic.Error for d in unit.diagnostics)
    if errors:
        result.parse_status = ParseStatus.PARTIAL
        result.diagnostics.append(
            ParseDiagnostic(message=f"Clang reported {errors} errors; dependency coverage is limited.")
        )
    module = ParsedSymbol(
        local_id="0",
        name=Path(path).name,
        qualified_name=path,
        kind=SymbolKind.MODULE,
        location=SourceLocation(start_line=1, end_line=max(1, lines), start_column=0, end_column=0),
        metadata={"binding": f"file:{path}"},
    )
    result.symbols.append(module)

    includes = {
        include.location.line: _inside(Path(include.include.name), stage)
        for include in unit.get_includes()
        if include.source and _inside(Path(include.source.name), stage) == path
    }
    stack = [(node, module) for node in reversed(list(unit.cursor.get_children()))]
    while stack:
        node, owner = stack.pop()
        if _cursor_path(node, stage) != path:
            continue
        if (kind := _KINDS.get(node.kind)) is not None and node.spelling and node.is_definition():
            key = _binding(node, path)
            owner = ParsedSymbol(
                local_id=str(len(result.symbols)),
                name=node.spelling,
                qualified_name=f"{path}::{node.displayname}"
                if owner is module
                else f"{owner.qualified_name}::{node.displayname}",
                signature=node.displayname,
                kind=kind,
                parent_local_id=owner.local_id,
                location=_location(node),
                metadata={"binding": key} if key else {},
            )
            result.symbols.append(owner)
        elif node.kind == CursorKind.INCLUSION_DIRECTIVE:
            target = includes.get(node.location.line)
            result.imports.append(node.spelling)
            result.references.append(
                ParsedReference(
                    reference_kind=ReferenceKind.IMPORT,
                    text=node.spelling,
                    source_local_id=owner.local_id,
                    location=_location(node),
                    metadata={"target": f"file:{target}"} if target in paths else {},
                )
            )
        elif node.kind in {CursorKind.CALL_EXPR, CursorKind.CXX_BASE_SPECIFIER}:
            target = node.referenced
            target_path = _cursor_path(target, stage) if target else None
            key = None
            if target is not None and target_path in paths and not errors:
                if not (target.kind == CursorKind.CXX_METHOD and target.is_virtual_method()) and (
                    options is not None
                    or (target_path == path and target.linkage == LinkageKind.INTERNAL and target.get_definition())
                ):
                    key = _binding(target, target_path)
            result.references.append(
                ParsedReference(
                    reference_kind=ReferenceKind.CALL if node.kind == CursorKind.CALL_EXPR else ReferenceKind.EXTENDS,
                    text=node.spelling or "<indirect>",
                    source_local_id=owner.local_id,
                    location=_location(node),
                    metadata={"target": key} if key else {},
                )
            )
        stack.extend((child, owner) for child in reversed(list(node.get_children())))
    return result


class NativeProject:
    def __init__(self, root: Path, stage: Path, sources: Iterable[tuple[str, str]]) -> None:
        self.stage = stage / "sources"
        self.stage.mkdir()
        self.paths: set[str] = set()
        for path, source in sources:
            self.paths.add(path)
            local = self.stage / path
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_text(source, encoding="utf-8", newline="")
        source_root = self.stage.as_posix()
        roots = [{"type": "directory-remap", "name": source_root, "external-contents": source_root}]
        self.overlay = stage / "overlay.json"
        self.overlay.write_text(json.dumps({"version": 0, "fallthrough": False, "roots": roots}), encoding="utf-8")
        self.commands, self.warnings = _commands(root.resolve(), self.stage, self.paths)
        self.index = Index.create()
        self.warnings.append(
            f"Clang build settings used for {len(self.commands)}/{len(self.paths)} native files. "
            "Without usable settings, only confirmed local static calls and indexed includes are linked."
        )

    def parse(self, source: str, path: str, language: Language) -> ParsedFile:
        return _parse(self.index, self.stage, path, language, source, self.commands.get(path), self.paths, self.overlay)

    def source(self, path: str) -> str:
        return (self.stage / path).read_bytes().decode("utf-8")
