"""Tree-sitter declarations and explicit ES-module bindings (no runtime execution)."""

from __future__ import annotations

import posixpath
from collections import defaultdict
from pathlib import PurePosixPath

import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language as Grammar
from tree_sitter import Node, Parser

from packages.core.enums import Language, ParseStatus, ReferenceKind, SymbolKind
from packages.core.models.ccim import ParsedFile, ParseDiagnostic, ParsedReference, ParsedSymbol, SourceLocation

_DECLARATIONS = {
    "function_declaration": SymbolKind.FUNCTION,
    "generator_function_declaration": SymbolKind.FUNCTION,
    "class_declaration": SymbolKind.CLASS,
    "interface_declaration": SymbolKind.INTERFACE,
    "enum_declaration": SymbolKind.ENUM,
    "method_definition": SymbolKind.METHOD,
}
_SHADOWING_FIELDS = {
    "variable_declarator": "name",
    "catch_clause": "parameter",
    "assignment_expression": "left",
    "augmented_assignment_expression": "left",
    "update_expression": "argument",
    "for_in_statement": "left",
    "arrow_function": "parameter",
}


def _text(data: bytes, node: Node) -> str:
    return data[node.start_byte:node.end_byte].decode()


def _location(node: Node) -> SourceLocation:
    # Use tuple access, as in the Java parser; Point attribute access crashed on Windows.
    start_line, start_column = node.start_point
    end_line, end_column = node.end_point
    return SourceLocation(
        start_line=start_line + 1,
        end_line=end_line + 1,
        start_column=start_column,
        end_column=end_column,
    )


def _walk(root: Node):
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.named_children))


def _pattern_names(data: bytes, pattern: Node):
    if pattern.type in {"identifier", "shorthand_property_identifier_pattern"}:
        yield _text(data, pattern)
    elif pattern.type in {"array_pattern", "object_pattern", "rest_pattern", "formal_parameters"}:
        for child in pattern.named_children:
            yield from _pattern_names(data, child)
    else:
        field = {
            "pair_pattern": "value",
            "assignment_pattern": "left",
            "object_assignment_pattern": "left",
            "optional_parameter": "pattern",
            "required_parameter": "pattern",
        }.get(pattern.type)
        if field and (child := pattern.child_by_field_name(field)):
            yield from _pattern_names(data, child)


def _relative(path: str, text: str) -> str | None:
    if text[:1] not in {"'", '"'} or "\\" in text or not text[1:-1].startswith(("./", "../")):
        return None
    target = posixpath.normpath(posixpath.join(posixpath.dirname(path), text[1:-1]))
    return target if not target.startswith("../") and target not in {".", ".."} else None


class ECMAScriptParser:
    name = "tree-sitter-ecmascript"
    version = "1"

    def __init__(self, language: Language) -> None:
        self.language = language

    def parse(self, source: str, path: str) -> ParsedFile:
        grammar = (
            tree_sitter_javascript.language()
            if self.language is Language.JAVASCRIPT
            else (
                tree_sitter_typescript.language_tsx()
                if PurePosixPath(path).suffix.lower() == ".tsx"
                else tree_sitter_typescript.language_typescript()
            )
        )
        data = source.encode()
        parser = Parser(Grammar(grammar))
        tree = parser.parse(data)
        root = tree.root_node
        file = ParsedFile(
            path=path,
            language=self.language,
            line_count=len(source.splitlines()),
            parse_status=ParseStatus.PARTIAL if root.has_error else ParseStatus.SUCCESS,
            parser_name=self.name,
            parser_version=self.version,
        )
        if root.has_error:
            file.diagnostics.append(ParseDiagnostic(message="Syntax errors in ECMAScript source."))
        module = ParsedSymbol(
            local_id="0",
            name=PurePosixPath(path).stem,
            qualified_name=path,
            kind=SymbolKind.MODULE,
            location=_location(root),
            metadata={"binding": f"{path}:"},
        )
        file.symbols.append(module)
        bindings: dict[str, list[tuple[str, str]]] = defaultdict(list)
        shadowed: set[str] = set()
        declarations: dict[int, ParsedSymbol] = {}

        def ref(node: Node, kind: ReferenceKind, text: str, owner: ParsedSymbol, **metadata: object) -> None:
            file.references.append(
                ParsedReference(
                    reference_kind=kind,
                    text=text,
                    location=_location(node),
                    source_local_id=owner.local_id,
                    metadata=metadata if not root.has_error else {},
                )
            )

        for node in _walk(root):
            value = node.child_by_field_name("value") if node.type == "variable_declarator" else None
            const_function = (
                value is not None
                and value.type in {"arrow_function", "function_expression", "generator_function"}
                and node.parent is not None
                and any(child.type == "const" for child in node.parent.children)
            )
            if node.type == "formal_parameters":
                shadowed.update(_pattern_names(data, node))
            elif not const_function and (field := _SHADOWING_FIELDS.get(node.type)):
                # Over-approximate shadowing; a missed edge is preferable to binding the wrong call.
                if pattern := node.child_by_field_name(field):
                    shadowed.update(_pattern_names(data, pattern))
            elif node.type == "import_statement":
                spec = node.child_by_field_name("source")
                if spec is None:
                    continue
                text = _text(data, spec)
                target = _relative(path, text)
                file.imports.append(text)
                ref(node, ReferenceKind.IMPORT, text, module, module=target, export="")
                if target is None or any(child.type == "type" for child in node.children):
                    continue
                clause = next((child for child in node.named_children if child.type == "import_clause"), None)
                if clause is None:
                    continue
                for child in clause.named_children:
                    if child.type == "identifier":
                        bindings[_text(data, child)].append((target, "default"))
                    elif child.type == "namespace_import" and child.named_children:
                        bindings[_text(data, child.named_children[-1])].append((target, "*"))
                    elif child.type == "named_imports":
                        for item in child.named_children:
                            name = item.child_by_field_name("name")
                            alias = item.child_by_field_name("alias") or name
                            if (
                                name is not None
                                and alias is not None
                                and not any(c.type == "type" for c in item.children)
                            ):
                                bindings[_text(data, alias)].append((target, _text(data, name)))
            elif const_function or node.type in _DECLARATIONS:
                name_node = node.child_by_field_name("name")
                if name_node is None or (const_function and name_node.type != "identifier"):
                    continue
                parent = node.parent
                while parent is not None and parent.id not in declarations:
                    parent = parent.parent
                owner = declarations.get(parent.id, module) if parent is not None else module
                name = _text(data, name_node)
                symbol = ParsedSymbol(
                    local_id=str(len(file.symbols)),
                    name=name,
                    qualified_name=f"{owner.qualified_name}::{name}",
                    kind=SymbolKind.FUNCTION if const_function else _DECLARATIONS[node.type],
                    parent_local_id=owner.local_id,
                    location=_location(node),
                )
                actual_parent = node.parent
                if const_function and actual_parent is not None:
                    actual_parent = actual_parent.parent
                exported = actual_parent is not None and actual_parent.type == "export_statement"
                scope = actual_parent.parent if exported else actual_parent
                if scope is not None and scope.type == "program" and not root.has_error:
                    local = f"{path}:local:{name}"
                    symbol.metadata["binding"] = local
                    bindings[name].append(("", local))
                    if exported:
                        export = "default" if any(c.type == "default" for c in actual_parent.children) else name
                        symbol.metadata["export_binding"] = f"{path}:{export}"
                elif node.type != "method_definition":
                    shadowed.add(name)
                declarations[node.id] = symbol
                file.symbols.append(symbol)
            elif node.type in {"function_expression", "generator_function"}:
                if name := node.child_by_field_name("name"):
                    shadowed.add(_text(data, name))

        for symbol in declarations.values():
            if symbol.name in shadowed:
                symbol.metadata.pop("export_binding", None)

        for node in _walk(root):
            if node.type != "call_expression":
                continue
            function = node.child_by_field_name("function")
            if function is None:
                continue
            parent = node.parent
            while parent is not None and parent.id not in declarations:
                parent = parent.parent
            owner = declarations.get(parent.id, module) if parent is not None else module
            name, member = _text(data, function), ""
            if function.type == "member_expression":
                receiver, prop = (function.child_by_field_name(field) for field in ("object", "property"))
                if receiver is not None and receiver.type == "identifier" and prop is not None:
                    name, member = _text(data, receiver), _text(data, prop)
            meta: dict[str, object] = {}
            options = bindings.get(name, ())
            if name not in shadowed and len(options) == 1:
                target, export = options[0]
                if not target and not member:
                    meta["target"] = export
                elif target and (export == "*") == bool(member):
                    meta = {"module": target, "export": member or export}
            ref(node, ReferenceKind.CALL, _text(data, function), owner, **meta)
        return file
