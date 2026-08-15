"""Lexical + import based Java resolver (no compiler, no type inference beyond declared types).

Resolution strategy, in order: enclosing/nested types -> explicit imports -> same package ->
wildcard imports. Call receivers are typed from fields, parameters, and local declarations
captured by the parser. Anything the strategy cannot prove stays UNRESOLVED or EXTERNAL.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from packages.core.enums import EdgeType, ReferenceKind, ResolutionStatus, SymbolKind
from packages.core.models.ccim import ParsedFile, ParsedReference, ParsedSymbol
from packages.parsers.java.parser import erase_generics
from packages.resolvers.base import DerivedEdge, ResolutionOutput, ResolvedReference, SymbolKey

RESOLVER_NAME = "java-lexical-resolver"
RESOLVER_VERSION = "1"

_TYPE_KINDS = {SymbolKind.CLASS, SymbolKind.INTERFACE, SymbolKind.ENUM}
_CALLABLE_KINDS = {SymbolKind.METHOD, SymbolKind.CONSTRUCTOR}
_JAVA_LANG = {
    "Object",
    "String",
    "Integer",
    "Long",
    "Double",
    "Float",
    "Boolean",
    "Character",
    "Byte",
    "Short",
    "Math",
    "System",
    "Thread",
    "Runnable",
    "Exception",
    "RuntimeException",
    "Error",
    "Throwable",
    "Iterable",
    "Comparable",
    "StringBuilder",
    "StringBuffer",
    "Class",
    "Enum",
    "Record",
    "Number",
    "Void",
    "Override",
    "Deprecated",
    "SuppressWarnings",
    "FunctionalInterface",
    "IllegalArgumentException",
    "IllegalStateException",
    "NullPointerException",
    "UnsupportedOperationException",
    "CharSequence",
    "AutoCloseable",
    "Cloneable",
}


@dataclass
class _TypeInfo:
    key: SymbolKey
    parents: tuple[str, ...]
    file: _FileScope
    methods: dict[str, list[tuple[SymbolKey, tuple[str, ...]]]] = field(default_factory=lambda: defaultdict(list))
    constructors: list[tuple[SymbolKey, tuple[str, ...]]] = field(default_factory=list)
    fields: dict[str, str | None] = field(default_factory=dict)
    supertypes: list[str] = field(default_factory=list)  # qualified names, resolved later
    external_supertypes: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _FileScope:
    package: str | None
    imports: tuple[str, ...]


class _Index:
    def __init__(self, files: Iterable[ParsedFile]) -> None:
        self.types: dict[str, _TypeInfo] = {}
        self.by_simple_name: dict[str, list[str]] = defaultdict(list)
        self.type_of_symbol: dict[SymbolKey, str] = {}  # declaring type qualified name
        self.packages: set[str] = set()
        for file in files:
            self.add(file)

    def add(self, file: ParsedFile) -> None:
        scope = _FileScope(file.package, tuple(file.imports))
        local_to_type: dict[str, str] = {}
        for sym in file.symbols:
            if sym.kind in _TYPE_KINDS:
                key = (file.path, sym.local_id)
                self.types[sym.qualified_name] = _TypeInfo(key, (*sym.extends, *sym.implements), scope)
                self.by_simple_name[sym.name].append(sym.qualified_name)
                self.packages.add(sym.qualified_name.rsplit(".", 1)[0])
                local_to_type[sym.local_id] = sym.qualified_name
        for sym in file.symbols:
            if sym.parent_local_id is None:
                continue
            key = (file.path, sym.local_id)
            if sym.kind in _TYPE_KINDS:
                self.type_of_symbol[key] = local_to_type.get(sym.parent_local_id, "")
                continue
            owner_qn = local_to_type.get(sym.parent_local_id) or self._owning_type(file, sym, local_to_type)
            if owner_qn is None:
                continue
            self.type_of_symbol[key] = owner_qn
            info = self.types[owner_qn]
            if sym.kind is SymbolKind.METHOD:
                info.methods[sym.name].append((key, tuple(sym.parameter_types or ())))
            elif sym.kind is SymbolKind.CONSTRUCTOR:
                info.constructors.append((key, tuple(sym.parameter_types or ())))
            elif sym.kind is SymbolKind.FIELD:
                info.fields[sym.name] = sym.type_text

    @staticmethod
    def _owning_type(file: ParsedFile, sym: ParsedSymbol, local_to_type: dict[str, str]) -> str | None:
        current = sym
        while current.parent_local_id is not None:
            parent = file.symbol_by_local_id(current.parent_local_id)
            if parent is None:
                return None
            if parent.local_id in local_to_type:
                return local_to_type[parent.local_id]
            current = parent
        return None


class JavaResolver:
    name = RESOLVER_NAME
    version = RESOLVER_VERSION

    def resolve(self, files: list[ParsedFile], *, sources: dict[str, str] | None = None) -> ResolutionOutput:
        scan = self.prepare(files)
        results = [reference for file in files for reference in scan.references(file)]
        return ResolutionOutput(self.name, self.version, results, list(scan.overrides()))

    def prepare(self, files: Iterable[ParsedFile]) -> _PreparedResolution:
        index = _Index(files)
        self._link_supertypes(index)
        return _PreparedResolution(self, index)

    # -- type resolution -----------------------------------------------------------------

    def _resolve_type_name(
        self, index: _Index, file: ParsedFile | _FileScope, name: str, enclosing: str | None
    ) -> tuple[ResolutionStatus, str | None, str]:
        """Returns (status, qualified name or None, strategy)."""
        base = erase_generics(name).rstrip("[]")
        if not base:
            return ResolutionStatus.UNRESOLVED, None, "empty"
        if base in index.types:
            return ResolutionStatus.RESOLVED, base, "qualified"
        if "." in base:
            head = base.split(".")[0]
            if head and head[0].isupper():
                status, outer, _ = self._resolve_type_name(index, file, head, enclosing)
                if outer:
                    candidate = f"{outer}.{'.'.join(base.split('.')[1:])}"
                    if candidate in index.types:
                        return ResolutionStatus.RESOLVED, candidate, "nested-qualified"
            return ResolutionStatus.EXTERNAL, None, "qualified-external"
        # Nested types of enclosing chain.
        current = enclosing
        while current:
            candidate = f"{current}.{base}"
            if candidate in index.types:
                return ResolutionStatus.RESOLVED, candidate, "nested"
            current = current.rsplit(".", 1)[0] if "." in current else None
            if current not in index.types:
                break
        # Explicit imports.
        for imp in file.imports:
            if imp.endswith("." + base) and not imp.endswith(".*"):
                if imp in index.types:
                    return ResolutionStatus.RESOLVED, imp, "import"
                return ResolutionStatus.EXTERNAL, None, "import-external"
        # Same package.
        same_pkg = f"{file.package}.{base}" if file.package else base
        if same_pkg in index.types:
            return ResolutionStatus.RESOLVED, same_pkg, "same-package"
        # Wildcard imports.
        for imp in file.imports:
            if imp.endswith(".*"):
                candidate = f"{imp[:-2]}.{base}"
                if candidate in index.types:
                    return ResolutionStatus.RESOLVED, candidate, "wildcard-import"
        if base in _JAVA_LANG:
            return ResolutionStatus.EXTERNAL, None, "java.lang"
        matches = index.by_simple_name.get(base, [])
        if len(matches) == 1:
            # Same simple name exists exactly once in the repository but is not imported:
            # treat as a low-confidence candidate rather than a fact.
            return ResolutionStatus.AMBIGUOUS, matches[0], "unimported-unique-name"
        if len(matches) > 1:
            return ResolutionStatus.AMBIGUOUS, None, "unimported-multiple"
        has_wildcard = any(imp.endswith(".*") for imp in file.imports)
        return (ResolutionStatus.EXTERNAL if has_wildcard else ResolutionStatus.UNRESOLVED), None, "unknown"

    def _link_supertypes(self, index: _Index) -> None:
        for info in index.types.values():
            enclosing = index.type_of_symbol.get(info.key) or None
            for name in info.parents:
                status, qn, _ = self._resolve_type_name(index, info.file, name, enclosing)
                if status is ResolutionStatus.RESOLVED and qn:
                    info.supertypes.append(qn)
                else:
                    info.external_supertypes.append(name)

    def _supertype_chain(self, index: _Index, qn: str) -> list[str]:
        seen: list[str] = []
        stack = [qn]
        while stack:
            current = stack.pop()
            info = index.types.get(current)
            if info is None:
                continue
            for s in info.supertypes:
                if s not in seen:
                    seen.append(s)
                    stack.append(s)
        return seen

    def _has_external_ancestor(self, index: _Index, qn: str) -> bool:
        for t in [qn, *self._supertype_chain(index, qn)]:
            info = index.types.get(t)
            if info and info.external_supertypes:
                return True
        return False

    # -- reference resolution ------------------------------------------------------------

    def _resolve_reference(
        self, index: _Index, file: ParsedFile, symbols: dict[str, ParsedSymbol], i: int, ref: ParsedReference
    ) -> ResolvedReference:
        if ref.reference_kind is ReferenceKind.IMPORT:
            return self._resolve_import(index, file, i, ref)

        source = symbols.get(ref.source_local_id) if ref.source_local_id is not None else None
        enclosing = self._enclosing_type(index, file.path, symbols, source)
        if ref.reference_kind in {ReferenceKind.TYPE_REFERENCE, ReferenceKind.EXTENDS, ReferenceKind.IMPLEMENTS}:
            status, qn, strategy = self._resolve_type_name(index, file, ref.member_name or ref.text, enclosing)
            edge_type = {
                ReferenceKind.EXTENDS: EdgeType.EXTENDS,
                ReferenceKind.IMPLEMENTS: EdgeType.IMPLEMENTS,
            }.get(ref.reference_kind, EdgeType.USES)
            target = index.types[qn].key if (qn and status is ResolutionStatus.RESOLVED) else None
            candidates = (index.types[qn].key,) if (qn and status is ResolutionStatus.AMBIGUOUS) else ()
            return ResolvedReference(
                file.path,
                i,
                status,
                target,
                edge_type if target else None,
                1.0 if target else None,
                candidates,
                {"strategy": strategy},
            )

        if ref.reference_kind is ReferenceKind.CALL:
            if ref.metadata.get("constructor"):
                return self._resolve_constructor(index, file, i, ref, enclosing)
            return self._resolve_call(index, file, i, ref, source, enclosing)

        return ResolvedReference(file.path, i, ResolutionStatus.NOT_ATTEMPTED)

    def _resolve_import(self, index: _Index, file: ParsedFile, i: int, ref: ParsedReference) -> ResolvedReference:
        name = ref.text
        if name.endswith(".*"):
            pkg = name[:-2]
            internal = pkg in index.packages
            return ResolvedReference(
                file.path,
                i,
                ResolutionStatus.EXTERNAL if not internal else ResolutionStatus.NOT_ATTEMPTED,
                evidence={"strategy": "wildcard"},
            )
        if name in index.types:
            return ResolvedReference(
                file.path,
                i,
                ResolutionStatus.RESOLVED,
                index.types[name].key,
                EdgeType.IMPORTS,
                1.0,
                evidence={"strategy": "import"},
            )
        if ref.metadata.get("static"):
            owner = name.rsplit(".", 1)[0]
            if owner in index.types:
                return ResolvedReference(
                    file.path,
                    i,
                    ResolutionStatus.RESOLVED,
                    index.types[owner].key,
                    EdgeType.IMPORTS,
                    1.0,
                    evidence={"strategy": "static-import-owner"},
                )
        return ResolvedReference(file.path, i, ResolutionStatus.EXTERNAL, evidence={"strategy": "import"})

    def _resolve_constructor(
        self, index: _Index, file: ParsedFile, i: int, ref: ParsedReference, enclosing: str | None
    ) -> ResolvedReference:
        status, qn, strategy = self._resolve_type_name(index, file, ref.receiver_text or "", enclosing)
        if status is not ResolutionStatus.RESOLVED or qn is None:
            return ResolvedReference(file.path, i, status, evidence={"strategy": strategy, "kind": "constructor"})
        info = index.types[qn]
        matching = [(k, params) for k, params in info.constructors if len(params) == ref.argument_count]
        if len(matching) == 1:
            return ResolvedReference(
                file.path,
                i,
                ResolutionStatus.RESOLVED,
                matching[0][0],
                EdgeType.CALLS,
                0.9,
                evidence={"strategy": "constructor-arity"},
            )
        if len(matching) > 1:
            return ResolvedReference(
                file.path,
                i,
                ResolutionStatus.AMBIGUOUS,
                None,
                None,
                None,
                tuple(k for k, _ in matching),
                {"strategy": "constructor-overloads"},
            )
        if not info.constructors and ref.argument_count == 0:
            # Implicit default constructor: instantiation of the type is still a fact.
            return ResolvedReference(
                file.path,
                i,
                ResolutionStatus.RESOLVED,
                info.key,
                EdgeType.USES,
                0.8,
                evidence={"strategy": "default-constructor"},
            )
        return ResolvedReference(
            file.path, i, ResolutionStatus.UNRESOLVED, evidence={"strategy": "constructor-no-match"}
        )

    def _resolve_call(
        self,
        index: _Index,
        file: ParsedFile,
        i: int,
        ref: ParsedReference,
        source: ParsedSymbol | None,
        enclosing: str | None,
    ) -> ResolvedReference:
        name = ref.member_name or ""
        receiver = ref.receiver_text
        receiver_node = ref.metadata.get("receiver_node")

        if receiver is None or receiver == "this":
            if enclosing is None:
                return ResolvedReference(file.path, i, ResolutionStatus.UNRESOLVED, evidence={"strategy": "no-scope"})
            return self._select_method(index, file, i, ref, enclosing, include_self=True, strategy="implicit-this")
        if receiver == "super":
            if enclosing is None:
                return ResolvedReference(file.path, i, ResolutionStatus.UNRESOLVED, evidence={"strategy": "no-scope"})
            return self._select_method(index, file, i, ref, enclosing, include_self=False, strategy="super")

        if receiver_node == "identifier":
            declared = self._declared_type_of(index, source, enclosing, receiver)
            if declared is not None:
                status, qn, strategy = self._resolve_type_name(index, file, declared, enclosing)
                if status is ResolutionStatus.RESOLVED and qn:
                    return self._select_method(
                        index, file, i, ref, qn, include_self=True, strategy=f"receiver-type:{strategy}"
                    )
                return ResolvedReference(
                    file.path,
                    i,
                    status if status is not ResolutionStatus.RESOLVED else ResolutionStatus.UNRESOLVED,
                    evidence={"strategy": f"receiver-type:{strategy}", "declared_type": declared},
                )
            if receiver[:1].isupper():
                status, qn, strategy = self._resolve_type_name(index, file, receiver, enclosing)
                if status is ResolutionStatus.RESOLVED and qn:
                    return self._select_method(index, file, i, ref, qn, include_self=True, strategy="static-receiver")
                return ResolvedReference(
                    file.path,
                    i,
                    status if status is not ResolutionStatus.RESOLVED else ResolutionStatus.UNRESOLVED,
                    evidence={"strategy": f"static-receiver:{strategy}"},
                )
            return ResolvedReference(
                file.path,
                i,
                ResolutionStatus.UNRESOLVED,
                evidence={"strategy": "unknown-receiver", "receiver": receiver},
            )

        if receiver_node == "field_access" and receiver.startswith("this."):
            field_name = receiver[len("this.") :]
            declared = self._declared_type_of(index, None, enclosing, field_name)
            if declared is not None:
                status, qn, strategy = self._resolve_type_name(index, file, declared, enclosing)
                if status is ResolutionStatus.RESOLVED and qn:
                    return self._select_method(index, file, i, ref, qn, include_self=True, strategy="this-field")
        return ResolvedReference(
            file.path,
            i,
            ResolutionStatus.UNRESOLVED,
            evidence={"strategy": "chained-or-complex-receiver", "receiver_node": receiver_node, "method": name},
        )

    def _declared_type_of(
        self, index: _Index, source: ParsedSymbol | None, enclosing: str | None, name: str
    ) -> str | None:
        if source is not None:
            local_types = source.metadata.get("local_types")
            if isinstance(local_types, dict) and name in local_types:
                return str(local_types[name])
        current = enclosing
        while current:
            info = index.types.get(current)
            if info is None:
                break
            for qn in [current, *self._supertype_chain(index, current)]:
                t = index.types.get(qn)
                if t and name in t.fields:
                    return t.fields[name]
            parent_key = index.type_of_symbol.get(info.key)
            current = parent_key or None
        return None

    def _select_method(
        self,
        index: _Index,
        file: ParsedFile,
        i: int,
        ref: ParsedReference,
        type_qn: str,
        *,
        include_self: bool,
        strategy: str,
    ) -> ResolvedReference:
        name = ref.member_name or ""
        search = ([type_qn] if include_self else []) + self._supertype_chain(index, type_qn)
        candidates: list[tuple[SymbolKey, tuple[str, ...]]] = []
        for qn in search:
            info = index.types.get(qn)
            if info is None:
                continue
            found = info.methods.get(name, [])
            if found:
                candidates = found
                break  # nearest declaration in the hierarchy wins
        if not candidates and include_self:
            # Unqualified call inside a nested type may target an outer class method.
            outer = index.type_of_symbol.get(index.types[type_qn].key) if type_qn in index.types else None
            if outer:
                return self._select_method(index, file, i, ref, outer, include_self=True, strategy=strategy + ":outer")
        if not candidates:
            status = (
                ResolutionStatus.EXTERNAL
                if self._has_external_ancestor(index, type_qn)
                else ResolutionStatus.UNRESOLVED
            )
            return ResolvedReference(
                file.path, i, status, evidence={"strategy": strategy, "type": type_qn, "method": name}
            )
        by_arity = [c for c in candidates if len(c[1]) == ref.argument_count]
        if not by_arity:
            varargs = [c for c in candidates if any(t.endswith("...") for t in c[1])]
            by_arity = varargs
        if len(by_arity) == 1:
            return ResolvedReference(
                file.path,
                i,
                ResolutionStatus.RESOLVED,
                by_arity[0][0],
                EdgeType.CALLS,
                1.0 if len(candidates) == 1 else 0.9,
                evidence={"strategy": strategy, "type": type_qn, "overloads": len(candidates)},
            )
        if len(by_arity) > 1:
            return ResolvedReference(
                file.path,
                i,
                ResolutionStatus.AMBIGUOUS,
                None,
                None,
                None,
                tuple(k for k, _ in by_arity),
                {"strategy": strategy, "type": type_qn, "reason": "overloads-same-arity"},
            )
        return ResolvedReference(
            file.path,
            i,
            ResolutionStatus.UNRESOLVED,
            evidence={"strategy": strategy, "type": type_qn, "reason": "arity-mismatch"},
        )

    @staticmethod
    def _enclosing_type(
        index: _Index, path: str, symbols: dict[str, ParsedSymbol], sym: ParsedSymbol | None
    ) -> str | None:
        while sym is not None:
            if sym.kind in _TYPE_KINDS:
                return sym.qualified_name
            owner = index.type_of_symbol.get((path, sym.local_id))
            if owner:
                return owner
            sym = symbols.get(sym.parent_local_id) if sym.parent_local_id else None
        return None

    # -- derived edges -------------------------------------------------------------------

    def _overrides(self, index: _Index) -> Iterator[DerivedEdge]:
        for qn, info in index.types.items():
            chain = self._supertype_chain(index, qn)
            if not chain:
                continue
            for name, methods in info.methods.items():
                for key, params in methods:
                    arity = len(params)
                    for super_qn in chain:
                        super_info = index.types.get(super_qn)
                        if super_info is None:
                            continue
                        for skey, super_params in super_info.methods.get(name, []):
                            if len(super_params) == arity:
                                yield DerivedEdge(key, skey, EdgeType.OVERRIDES, 0.9, {"strategy": "name-arity"})


@dataclass(frozen=True)
class _PreparedResolution:
    resolver: JavaResolver
    index: _Index

    def references(self, file: ParsedFile) -> Iterator[ResolvedReference]:
        symbols = {symbol.local_id: symbol for symbol in file.symbols}
        for i, ref in enumerate(file.references):
            yield self.resolver._resolve_reference(self.index, file, symbols, i, ref)

    def overrides(self) -> Iterator[DerivedEdge]:
        return self.resolver._overrides(self.index)
