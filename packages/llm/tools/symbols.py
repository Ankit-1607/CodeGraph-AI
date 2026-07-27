"""Symbol lookup and source retrieval tools."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field

from packages.core.enums import SymbolKind
from packages.core.exceptions import SymbolNotFoundError
from packages.graph.service import GraphService
from packages.llm.tools.registry import ToolContext, ToolRegistry, ToolSpec
from packages.storage.repositories.core import FileStore, SymbolStore, to_graph_node


class SymbolRef(BaseModel):
    symbol_id: uuid.UUID
    symbol_version_id: uuid.UUID
    qualified_name: str
    name: str
    kind: str
    signature: str | None
    file_path: str
    start_line: int
    end_line: int
    package: str | None = None


class ResolveSymbolRequest(BaseModel):
    symbol_id: uuid.UUID | None = None
    qualified_name: str | None = Field(default=None, max_length=2048)
    name: str | None = Field(default=None, max_length=256, description="simple name; may be ambiguous")
    kinds: list[SymbolKind] | None = None
    limit: int = Field(default=10, ge=1, le=50)


class ResolveSymbolResponse(BaseModel):
    status: str  # RESOLVED | AMBIGUOUS | NOT_FOUND
    match: SymbolRef | None = None
    candidates: list[SymbolRef] = Field(default_factory=list)


class SearchSymbolsRequest(BaseModel):
    query: str = Field(min_length=1, max_length=256)
    kinds: list[SymbolKind] | None = None
    limit: int = Field(default=20, ge=1, le=100)


class SearchSymbolsResponse(BaseModel):
    items: list[SymbolRef]
    total: int


class GetSourceRequest(BaseModel):
    symbol_id: uuid.UUID
    context_lines: int = Field(default=0, ge=0, le=30)
    max_lines: int = Field(default=120, ge=1, le=400)


class GetSourceResponse(BaseModel):
    symbol: SymbolRef
    file_path: str
    start_line: int
    end_line: int
    content: str
    truncated: bool


def _ref(sv, path: str, package: str | None) -> SymbolRef:  # noqa: ANN001
    return SymbolRef(
        symbol_id=sv.symbol_id,
        symbol_version_id=sv.id,
        qualified_name=sv.qualified_name,
        name=sv.name,
        kind=sv.kind,
        signature=sv.signature,
        file_path=path,
        start_line=sv.start_line,
        end_line=sv.end_line,
        package=package,
    )


def resolve_symbol(ctx: ToolContext, req: ResolveSymbolRequest) -> ResolveSymbolResponse:
    symbols = SymbolStore(ctx.session)
    files = FileStore(ctx.session)
    paths, packages = files.path_map(ctx.revision.id), files.package_map(ctx.revision.id)
    if req.symbol_id is not None:
        try:
            sv = symbols.resolve_in_revision(ctx.revision.id, req.symbol_id)
        except SymbolNotFoundError:
            return ResolveSymbolResponse(status="NOT_FOUND")
        return ResolveSymbolResponse(
            status="RESOLVED", match=_ref(sv, paths.get(sv.file_id, ""), packages.get(sv.file_id))
        )
    if req.qualified_name:
        rows = symbols.find_by_qualified_name(ctx.revision.id, req.qualified_name)
        if not rows:
            # Allow `Class.method` without parameter list.
            rows, _ = symbols.search(ctx.revision.id, query=req.qualified_name, kinds=req.kinds, limit=req.limit)
            rows = [
                r
                for r in rows
                if r.qualified_name == req.qualified_name or r.qualified_name.startswith(req.qualified_name + "(")
            ]
    elif req.name:
        rows, _ = symbols.search(ctx.revision.id, query=req.name, kinds=req.kinds, limit=req.limit)
        exact = [r for r in rows if r.name == req.name]
        rows = exact or rows
    else:
        return ResolveSymbolResponse(status="NOT_FOUND")
    refs = [_ref(r, paths.get(r.file_id, ""), packages.get(r.file_id)) for r in rows]
    if len(refs) == 1:
        return ResolveSymbolResponse(status="RESOLVED", match=refs[0])
    if not refs:
        return ResolveSymbolResponse(status="NOT_FOUND")
    return ResolveSymbolResponse(status="AMBIGUOUS", candidates=refs[: req.limit])


def search_symbols(ctx: ToolContext, req: SearchSymbolsRequest) -> SearchSymbolsResponse:
    rows, total = SymbolStore(ctx.session).search(ctx.revision.id, query=req.query, kinds=req.kinds, limit=req.limit)
    files = FileStore(ctx.session)
    paths, packages = files.path_map(ctx.revision.id), files.package_map(ctx.revision.id)
    return SearchSymbolsResponse(
        items=[_ref(r, paths.get(r.file_id, ""), packages.get(r.file_id)) for r in rows], total=total
    )


def get_symbol_source(ctx: ToolContext, req: GetSourceRequest) -> GetSourceResponse:
    svc = GraphService(ctx.session)
    node, text, start, end = svc.source(ctx.revision, req.symbol_id, context_lines=req.context_lines)
    lines = text.splitlines()
    truncated = len(lines) > req.max_lines
    if truncated:
        lines = lines[: req.max_lines]
        end = start + len(lines) - 1
    sv = svc.symbol_version(ctx.revision, req.symbol_id)
    return GetSourceResponse(
        symbol=_ref(sv, node.file_path, node.package),
        file_path=node.file_path,
        start_line=start,
        end_line=end,
        content="\n".join(lines),
        truncated=truncated,
    )


def register(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            "resolve_symbol",
            "Find a symbol by id, qualified name, or simple name.",
            ResolveSymbolRequest,
            ResolveSymbolResponse,
            resolve_symbol,
        )
    )
    registry.register(
        ToolSpec(
            "search_symbols",
            "Substring search over symbol names in the revision.",
            SearchSymbolsRequest,
            SearchSymbolsResponse,
            search_symbols,
        )
    )
    registry.register(
        ToolSpec(
            "get_symbol_source",
            "Retrieve stored source text for a symbol.",
            GetSourceRequest,
            GetSourceResponse,
            get_symbol_source,
        )
    )


__all__ = ["register", "to_graph_node"]
