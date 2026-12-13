"""Conservative static extraction of Python declarations and use sites."""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import PurePosixPath

from packages.core.enums import Language, ParseStatus, ReferenceKind, SymbolKind
from packages.core.models.ccim import ParsedFile, ParseDiagnostic, ParsedReference, ParsedSymbol, SourceLocation


def _location(node: ast.expr | ast.stmt) -> SourceLocation:
    return SourceLocation(
        start_line=node.lineno,
        end_line=node.end_lineno or node.lineno,
        start_column=node.col_offset,
        end_column=node.end_col_offset or 0,
    )


def _name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and (base := _name(node.value)):
        return f"{base}.{node.attr}"
    return None


class _Scope:
    def __init__(self, owner: ParsedSymbol, parent: _Scope | None = None) -> None:
        self.owner = owner
        self.parent = parent
        self.bindings: dict[str, list[str | None]] = defaultdict(list)
        self.imported_modules: dict[str, str] = {}

    def qualify(self, name: str) -> str | None:
        base, _, rest = name.partition(".")
        scope: _Scope | None = self
        while scope is not None:
            if base in scope.bindings:
                targets = scope.bindings[base]
                if len(targets) == 1 and (target := targets[0]) is not None:
                    if prefix := scope.imported_modules.get(base):
                        qualified = f"{base}.{rest}" if rest else base
                        return qualified if qualified.startswith(f"{prefix}.") else None
                    return f"{target}.{rest}" if rest else target
                return None
            scope = scope.parent
        return None


class _Extractor(ast.NodeVisitor):
    def __init__(self, file: ParsedFile, module: ParsedSymbol, package: str) -> None:
        self.file = file
        self.scope = _Scope(module)
        self.package = package
        self.sites: list[tuple[_Scope, ParsedReference]] = []
        self.declarations: list[tuple[_Scope, ParsedSymbol]] = []
        self.conditional = 0

    def _body(self, body: list[ast.stmt]) -> None:
        for stmt in body:
            if isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef, ast.Import, ast.ImportFrom)):
                self.visit(stmt)
            else:
                self.conditional += 1
                self.visit(stmt)
                self.conditional -= 1

    def _declare(self, node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef, kind: SymbolKind) -> ParsedSymbol:
        owner = self.scope.owner
        qn = f"{owner.qualified_name}.{node.name}"
        symbol = ParsedSymbol(
            local_id=str(len(self.file.symbols)),
            name=node.name,
            qualified_name=qn,
            kind=kind,
            parent_local_id=owner.local_id,
            location=_location(node),
        )
        self.file.symbols.append(symbol)
        self.declarations.append((self.scope, symbol))
        self.scope.bindings[node.name].append(None if self.conditional or node.decorator_list else qn)
        return symbol

    def _reference(self, kind: ReferenceKind, node: ast.expr | ast.stmt, name: str, *, direct: bool = False) -> None:
        ref = ParsedReference(
            reference_kind=kind,
            text=name,
            location=_location(node),
            source_local_id=self.scope.owner.local_id,
        )
        self.file.references.append(ref)
        if direct:
            ref.metadata["target"] = name
        else:
            self.sites.append((self.scope, ref))

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        symbol = self._declare(node, SymbolKind.CLASS)
        previous = self.scope
        for base in node.bases:
            self._reference(ReferenceKind.EXTENDS, base, _name(base) or ast.unparse(base))
            self.file.references[-1].source_local_id = symbol.local_id
        self.scope = _Scope(symbol, previous)
        conditional, self.conditional = self.conditional, 0
        self._body(node.body)
        self.conditional, self.scope = conditional, previous

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        previous = self.scope
        kind = SymbolKind.METHOD if previous.owner.kind is SymbolKind.CLASS else SymbolKind.FUNCTION
        symbol = self._declare(node, kind)
        self.scope = _Scope(symbol, previous.parent if kind is SymbolKind.METHOD else previous)
        args = node.args
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
            if arg is not None:
                self.scope.bindings[arg.arg].append(None)
        conditional, self.conditional = self.conditional, 0
        self._body(node.body)
        self.conditional, self.scope = conditional, previous

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.scope.bindings[node.id].append(None)

    def visit_Global(self, node: ast.Global | ast.Nonlocal) -> None:
        for name in node.names:
            self.scope.bindings[name].append(None)
            scope = self.scope.parent
            while scope is not None:
                scope.bindings[name].append(None)
                scope = scope.parent

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self.visit_Global(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.scope.bindings[node.name].append(None)
        self.generic_visit(node)

    def visit_MatchAs(self, node: ast.MatchAs | ast.MatchStar) -> None:
        if node.name:
            self.scope.bindings[node.name].append(None)
        self.generic_visit(node)

    def visit_MatchStar(self, node: ast.MatchStar) -> None:
        self.visit_MatchAs(node)

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        if node.rest:
            self.scope.bindings[node.rest].append(None)
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.file.imports.append(alias.name)
            self._reference(ReferenceKind.IMPORT, node, alias.name, direct=True)
            base = alias.name.split(".")[0]
            self.scope.bindings[alias.asname or base].append(
                None if self.conditional else alias.name if alias.asname else base
            )
            if alias.asname is None and not self.conditional:
                self.scope.imported_modules[base] = alias.name

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        parts = self.package.split(".") if self.package else []
        valid = not node.level or node.level <= len(parts)
        base = ".".join(parts[: len(parts) - node.level + 1]) if node.level and valid else ""
        module = ".".join(filter(None, (base, node.module)))
        for alias in node.names:
            target = ".".join(filter(None, (module, alias.name)))
            self.file.imports.append(target)
            known = valid and alias.name != "*"
            if not known and alias.name == "*":
                self.scope.bindings["*"].append(None)
            self._reference(ReferenceKind.IMPORT, node, target, direct=known)
            self.scope.bindings[alias.asname or alias.name].append(target if known and not self.conditional else None)

    def visit_Call(self, node: ast.Call) -> None:
        self._reference(ReferenceKind.CALL, node, _name(node.func) or ast.unparse(node.func))
        self.generic_visit(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        previous = self.scope
        self.scope = _Scope(previous.owner, previous)
        self.scope.bindings["*"].append(None)
        self.visit(node.body)
        self.scope = previous

    def visit_ListComp(self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp) -> None:
        previous = self.scope
        self.scope = _Scope(previous.owner, previous)
        self.scope.bindings["*"].append(None)
        self.generic_visit(node)
        self.scope = previous

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self.visit_ListComp(node)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self.visit_ListComp(node)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self.visit_ListComp(node)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        if isinstance(node.target, ast.Name):
            scope: _Scope | None = self.scope
            while scope:
                scope.bindings[node.target.id].append(None)
                scope = scope.parent
        self.visit(node.value)

    def finish(self) -> None:
        for scope, symbol in self.declarations:
            symbol.metadata["bindable"] = (
                scope.owner.metadata.get("bindable", True) is True
                and "*" not in scope.bindings
                and scope.bindings[symbol.name] == [symbol.qualified_name]
            )
        for scope, ref in self.sites:
            # Star imports provide no reliable binding information.
            cursor: _Scope | None = scope
            while cursor is not None:
                if "*" in cursor.bindings:
                    break
                cursor = cursor.parent
            else:
                if target := scope.qualify(ref.text):
                    ref.metadata["target"] = target


class PythonParser:
    name = "python-ast"
    version = "1"
    language = Language.PYTHON

    def parse(self, source: str, path: str) -> ParsedFile:
        parts = PurePosixPath(path).with_suffix("").parts
        if parts[0] == "src" and len(parts) > 1:
            parts = parts[1:]
        if parts[-1] == "__init__" and len(parts) > 1:
            parts = parts[:-1]
            package = ".".join(parts)
        else:
            package = ".".join(parts[:-1])
        qualified = ".".join(parts)
        lines = source.splitlines()
        file = ParsedFile(
            path=path,
            language=self.language,
            parse_status=ParseStatus.SUCCESS,
            package=package,
            line_count=len(lines),
            parser_name=self.name,
            parser_version=self.version,
        )
        try:
            tree = ast.parse(source, filename=path)
        except SyntaxError as exc:
            file.parse_status = ParseStatus.FAILED
            diagnostic = f"Python syntax error on line {exc.lineno or 1}: {exc.msg}"
            file.diagnostics.append(ParseDiagnostic(message=diagnostic))
            return file
        module = ParsedSymbol(
            local_id="0",
            name=parts[-1],
            qualified_name=qualified,
            kind=SymbolKind.MODULE,
            location=SourceLocation(start_line=1, end_line=max(1, len(lines)), start_column=0, end_column=0),
        )
        file.symbols.append(module)
        extractor = _Extractor(file, module, package)
        extractor._body(tree.body)
        extractor.finish()
        return file
