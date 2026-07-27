"""Tree-sitter based Java syntax extractor.

Produces declarations, imports, inheritance clauses, and *syntactic* call sites. It performs
no semantic resolution: every reference is emitted with `NOT_ATTEMPTED`.
"""

from __future__ import annotations

import re

import tree_sitter_java
from tree_sitter import Language as TSLanguage
from tree_sitter import Node, Parser

from packages.core.enums import Language, ParseStatus, ReferenceKind, ResolutionStatus, SymbolKind
from packages.core.models.ccim import (
    ParsedFile,
    ParseDiagnostic,
    ParsedReference,
    ParsedSymbol,
    SourceLocation,
)

PARSER_NAME = "tree-sitter-java"
PARSER_VERSION = "1"  # bump when extraction output changes

_MAX_DIAGNOSTICS = 50
_TYPE_DECLARATIONS = {
    "class_declaration": SymbolKind.CLASS,
    "interface_declaration": SymbolKind.INTERFACE,
    "enum_declaration": SymbolKind.ENUM,
    "record_declaration": SymbolKind.CLASS,
    "annotation_type_declaration": SymbolKind.INTERFACE,
}
_VISIBILITY = ("public", "private", "protected")
_GENERIC_RE = re.compile(r"<.*>", re.DOTALL)


def _text(node: Node | None) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None and node.text else ""


def _location(node: Node) -> SourceLocation:
    return SourceLocation(
        start_line=node.start_point[0] + 1,
        end_line=node.end_point[0] + 1,
        start_column=node.start_point[1],
        end_column=node.end_point[1],
    )


def erase_generics(type_text: str) -> str:
    """`List<Order>[]` -> `List[]`; keeps array markers, drops type arguments and whitespace."""
    return _GENERIC_RE.sub("", type_text).replace(" ", "")


class _Scope:
    __slots__ = ("local_id", "local_types", "qualified_name")

    def __init__(
        self,
        local_id: str | None,
        qualified_name: str,
        local_types: dict[str, str] | None = None,
    ) -> None:
        self.local_id = local_id
        self.qualified_name = qualified_name
        # name -> declared type text for parameters and locals of the enclosing callable
        self.local_types = local_types


class JavaParser:
    name = PARSER_NAME
    version = PARSER_VERSION
    language = Language.JAVA

    def __init__(self) -> None:
        self._parser = Parser(TSLanguage(tree_sitter_java.language()))

    def parse(self, source: str, path: str) -> ParsedFile:
        data = source.encode("utf-8")
        tree = self._parser.parse(data)
        root = tree.root_node
        line_count = source.count("\n") + (1 if source and not source.endswith("\n") else 0)
        result = ParsedFile(
            path=path,
            language=Language.JAVA,
            parse_status=ParseStatus.SUCCESS,
            line_count=line_count,
            parser_name=self.name,
            parser_version=self.version,
        )
        if root.type != "program":
            result.parse_status = ParseStatus.FAILED
            result.diagnostics.append(ParseDiagnostic(message="no program node produced"))
            return result

        extractor = _Extractor(result)
        extractor.run(root)

        if root.has_error:
            result.parse_status = ParseStatus.PARTIAL if result.symbols else ParseStatus.FAILED
        return result


class _Extractor:
    def __init__(self, result: ParsedFile) -> None:
        self.result = result
        self._counter = 0
        self._package = ""

    def _next_id(self) -> str:
        self._counter += 1
        return f"s{self._counter}"

    def run(self, root: Node) -> None:
        self._collect_diagnostics(root)
        for child in root.children:
            if child.type == "package_declaration":
                self._package = _text(self._identifier_child(child))
                self.result.package = self._package or None
            elif child.type == "import_declaration":
                self._import(child)
        file_scope = _Scope(None, self._package)
        for child in root.children:
            if child.type in _TYPE_DECLARATIONS:
                self._type_declaration(child, file_scope)
            elif child.type not in {"package_declaration", "import_declaration"}:
                # Top-level statements (e.g. error recovery) may still contain calls.
                self._walk_body(child, file_scope)

    # -- diagnostics ---------------------------------------------------------------------

    def _collect_diagnostics(self, root: Node) -> None:
        stack = [root]
        while stack and len(self.result.diagnostics) < _MAX_DIAGNOSTICS:
            node = stack.pop()
            if node.is_error or node.is_missing:
                label = "missing" if node.is_missing else "syntax error"
                self.result.diagnostics.append(
                    ParseDiagnostic(message=f"{label}: {_text(node)[:80]!r}", location=_location(node))
                )
            if node.has_error:
                stack.extend(node.children)

    # -- declarations --------------------------------------------------------------------

    @staticmethod
    def _identifier_child(node: Node) -> Node | None:
        for child in node.children:
            if child.type in {"scoped_identifier", "identifier"}:
                return child
        return None

    def _import(self, node: Node) -> None:
        ident = self._identifier_child(node)
        if ident is None:
            return
        name = _text(ident)
        is_static = any(c.type == "static" for c in node.children)
        is_wildcard = any(c.type == "asterisk" for c in node.children)
        if is_wildcard:
            name = f"{name}.*"
        self.result.imports.append(name)
        self.result.references.append(
            ParsedReference(
                reference_kind=ReferenceKind.IMPORT,
                text=name,
                location=_location(node),
                metadata={"static": is_static, "wildcard": is_wildcard},
            )
        )

    @staticmethod
    def _modifiers(node: Node) -> tuple[list[str], str | None, list[str]]:
        mods: list[str] = []
        annotations: list[str] = []
        for child in node.children:
            if child.type == "modifiers":
                for m in child.children:
                    if m.type in {"annotation", "marker_annotation"}:
                        annotations.append(_text(m))
                    else:
                        mods.append(_text(m))
        visibility = next((m for m in mods if m in _VISIBILITY), None)
        return mods, visibility, annotations

    @staticmethod
    def _type_list(node: Node | None) -> list[str]:
        if node is None:
            return []
        names: list[str] = []
        for child in node.children:
            if child.type == "type_list":
                names.extend(_text(t) for t in child.named_children)
            elif child.is_named:
                names.append(_text(child))
        return names

    def _type_declaration(self, node: Node, scope: _Scope) -> None:
        kind = _TYPE_DECLARATIONS[node.type]
        name = _text(node.child_by_field_name("name"))
        if not name:
            return
        qualified = f"{scope.qualified_name}.{name}" if scope.qualified_name else name
        mods, visibility, annotations = self._modifiers(node)

        extends: list[str] = []
        implements: list[str] = []
        for child in node.children:
            if child.type == "superclass":
                extends.extend(self._type_list(child))
            elif child.type == "super_interfaces":
                implements.extend(self._type_list(child))
            elif child.type == "extends_interfaces":
                extends.extend(self._type_list(child))

        local_id = self._next_id()
        symbol = ParsedSymbol(
            local_id=local_id,
            kind=kind,
            name=name,
            qualified_name=qualified,
            parent_local_id=scope.local_id,
            visibility=visibility,
            location=_location(node),
            modifiers=mods,
            extends=extends,
            implements=implements,
            metadata={"annotations": annotations, "java_node": node.type},
        )
        self.result.symbols.append(symbol)
        for type_name in extends:
            self._type_reference(node, type_name, ReferenceKind.EXTENDS, local_id)
        for type_name in implements:
            self._type_reference(node, type_name, ReferenceKind.IMPLEMENTS, local_id)

        inner = _Scope(local_id, qualified)
        if node.type == "record_declaration":
            params = node.child_by_field_name("parameters")
            if params is not None:
                self._record_components(params, inner)
        body = node.child_by_field_name("body")
        if body is not None:
            self._type_body(body, inner)

    def _record_components(self, params: Node, scope: _Scope) -> None:
        for p in params.named_children:
            if p.type != "formal_parameter":
                continue
            name = _text(p.child_by_field_name("name"))
            type_text = _text(p.child_by_field_name("type"))
            self.result.symbols.append(
                ParsedSymbol(
                    local_id=self._next_id(),
                    kind=SymbolKind.FIELD,
                    name=name,
                    qualified_name=f"{scope.qualified_name}.{name}",
                    parent_local_id=scope.local_id,
                    visibility="private",
                    location=_location(p),
                    type_text=type_text,
                    modifiers=["final"],
                )
            )

    def _type_body(self, body: Node, scope: _Scope) -> None:
        for child in body.children:
            if child.type in _TYPE_DECLARATIONS:
                self._type_declaration(child, scope)
            elif child.type in {"method_declaration", "constructor_declaration"}:
                self._callable(child, scope)
            elif child.type in {"field_declaration", "constant_declaration"}:
                self._field(child, scope)
            elif child.type == "enum_constant":
                self._enum_constant(child, scope)
            elif child.type == "enum_body_declarations":
                self._type_body(child, scope)
            elif child.type in {"static_initializer", "block"}:
                self._walk_body(child, scope)

    def _enum_constant(self, node: Node, scope: _Scope) -> None:
        name = _text(node.child_by_field_name("name"))
        if not name:
            return
        self.result.symbols.append(
            ParsedSymbol(
                local_id=self._next_id(),
                kind=SymbolKind.FIELD,
                name=name,
                qualified_name=f"{scope.qualified_name}.{name}",
                parent_local_id=scope.local_id,
                visibility="public",
                location=_location(node),
                type_text=scope.qualified_name.rsplit(".", 1)[-1],
                modifiers=["static", "final"],
                metadata={"enum_constant": True},
            )
        )
        args = node.child_by_field_name("arguments")
        if args is not None:
            self._walk_body(args, scope)

    def _field(self, node: Node, scope: _Scope) -> None:
        mods, visibility, annotations = self._modifiers(node)
        type_text = _text(node.child_by_field_name("type"))
        for decl in node.children:
            if decl.type != "variable_declarator":
                continue
            name = _text(decl.child_by_field_name("name"))
            if not name:
                continue
            local_id = self._next_id()
            self.result.symbols.append(
                ParsedSymbol(
                    local_id=local_id,
                    kind=SymbolKind.FIELD,
                    name=name,
                    qualified_name=f"{scope.qualified_name}.{name}",
                    parent_local_id=scope.local_id,
                    visibility=visibility,
                    location=_location(decl),
                    modifiers=mods,
                    type_text=type_text or None,
                    metadata={"annotations": annotations},
                )
            )
            if type_text:
                self._type_reference(node, type_text, ReferenceKind.TYPE_REFERENCE, local_id)
            value = decl.child_by_field_name("value")
            if value is not None:
                self._walk_body(value, _Scope(local_id, f"{scope.qualified_name}.{name}"))

    def _callable(self, node: Node, scope: _Scope) -> None:
        is_ctor = node.type == "constructor_declaration"
        name = _text(node.child_by_field_name("name"))
        if not name:
            return
        mods, visibility, annotations = self._modifiers(node)
        params_node = node.child_by_field_name("parameters")
        param_types: list[str] = []
        param_names: list[str] = []
        if params_node is not None:
            for p in params_node.named_children:
                if p.type in {"formal_parameter", "spread_parameter"}:
                    type_node = p.child_by_field_name("type")
                    if type_node is None:  # spread_parameter has no field names
                        type_node = next(
                            (
                                c
                                for c in p.named_children
                                if c.type not in {"modifiers", "variable_declarator", "identifier"}
                            ),
                            None,
                        )
                    t = _text(type_node)
                    if p.type == "spread_parameter":
                        t += "..."
                    param_types.append(t)
                    name_node = p.child_by_field_name("name") or next(
                        (c for c in p.children if c.type in {"identifier", "variable_declarator"}),
                        None,
                    )
                    param_names.append(_text(name_node))
        signature = f"{name}({','.join(erase_generics(t) for t in param_types)})"
        qualified = f"{scope.qualified_name}.{signature}"
        return_type = None if is_ctor else _text(node.child_by_field_name("type")) or None

        local_id = self._next_id()
        local_types = dict(zip(param_names, param_types, strict=False))
        self.result.symbols.append(
            ParsedSymbol(
                local_id=local_id,
                kind=SymbolKind.CONSTRUCTOR if is_ctor else SymbolKind.METHOD,
                name=name,
                qualified_name=qualified,
                signature=signature,
                parent_local_id=scope.local_id,
                visibility=visibility,
                location=_location(node),
                modifiers=mods,
                type_text=return_type,
                parameter_types=param_types,
                metadata={
                    "annotations": annotations,
                    "parameter_names": param_names,
                    "local_types": local_types,
                },
            )
        )
        inner = _Scope(local_id, qualified, local_types)
        if return_type and return_type != "void":
            self._type_reference(node, return_type, ReferenceKind.TYPE_REFERENCE, local_id)
        for t in param_types:
            self._type_reference(node, t.removesuffix("..."), ReferenceKind.TYPE_REFERENCE, local_id)
        body = node.child_by_field_name("body")
        if body is not None:
            self._walk_body(body, inner)

    # -- references ----------------------------------------------------------------------

    def _type_reference(self, node: Node, type_text: str, kind: ReferenceKind, source_local_id: str) -> None:
        base = erase_generics(type_text).rstrip("[]")
        if not base or base in _PRIMITIVES:
            return
        self.result.references.append(
            ParsedReference(
                reference_kind=kind,
                text=type_text,
                location=_location(node),
                source_local_id=source_local_id,
                member_name=base,
            )
        )

    def _walk_body(self, node: Node, scope: _Scope) -> None:
        stack = [node]
        while stack:
            current = stack.pop()
            if current.type == "method_invocation":
                self._method_invocation(current, scope)
            elif current.type == "object_creation_expression":
                self._object_creation(current, scope)
            elif current.type in {"local_variable_declaration", "enhanced_for_statement"}:
                self._record_local_types(current, scope)
            elif current.type in _TYPE_DECLARATIONS:
                # Local/anonymous classes: declare them under the current scope.
                self._type_declaration(current, scope)
                continue
            elif current.type == "class_body":
                # Anonymous class body: members are attributed to the enclosing scope.
                self._type_body(current, scope)
                continue
            stack.extend(reversed(current.children))

    @staticmethod
    def _record_local_types(node: Node, scope: _Scope) -> None:
        if scope.local_types is None:
            return
        type_text = _text(node.child_by_field_name("type"))
        if not type_text:
            return
        if node.type == "enhanced_for_statement":
            name = _text(node.child_by_field_name("name"))
            if name:
                scope.local_types.setdefault(name, type_text)
            return
        for decl in node.children:
            if decl.type == "variable_declarator":
                name = _text(decl.child_by_field_name("name"))
                if name:
                    scope.local_types.setdefault(name, type_text)

    def _method_invocation(self, node: Node, scope: _Scope) -> None:
        receiver = node.child_by_field_name("object")
        name = _text(node.child_by_field_name("name"))
        args = node.child_by_field_name("arguments")
        argc = len(args.named_children) if args is not None else 0
        self.result.references.append(
            ParsedReference(
                reference_kind=ReferenceKind.CALL,
                text=_text(node),
                location=_location(node),
                source_local_id=scope.local_id,
                resolution_status=ResolutionStatus.NOT_ATTEMPTED,
                receiver_text=_text(receiver) or None,
                member_name=name,
                argument_count=argc,
                metadata={"receiver_node": receiver.type if receiver is not None else None},
            )
        )

    def _object_creation(self, node: Node, scope: _Scope) -> None:
        type_node = node.child_by_field_name("type")
        args = node.child_by_field_name("arguments")
        argc = len(args.named_children) if args is not None else 0
        type_text = _text(type_node)
        self.result.references.append(
            ParsedReference(
                reference_kind=ReferenceKind.CALL,
                text=_text(node),
                location=_location(node),
                source_local_id=scope.local_id,
                receiver_text=erase_generics(type_text),
                member_name="<init>",
                argument_count=argc,
                metadata={"constructor": True, "type_text": type_text},
            )
        )


_PRIMITIVES = {
    "void",
    "boolean",
    "byte",
    "char",
    "short",
    "int",
    "long",
    "float",
    "double",
    "var",
}
