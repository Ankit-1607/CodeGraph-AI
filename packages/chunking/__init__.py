"""Structure-aware chunking: one chunk per method/constructor/type, with graph-derived metadata."""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy.orm import Session

from packages.core.enums import EdgeType, SymbolKind
from packages.graph.builder import RevisionGraph
from packages.storage.models.analysis import CodeChunkRow
from packages.storage.models.core import SymbolVersionRow

CHUNKER_VERSION = "1"
CHUNK_KINDS = {SymbolKind.FUNCTION, SymbolKind.METHOD, SymbolKind.CONSTRUCTOR,
               SymbolKind.CLASS, SymbolKind.INTERFACE, SymbolKind.ENUM}
_MAX_SOURCE_CHARS = 6000


@dataclass(frozen=True)
class Chunk:
    symbol_version_id: uuid.UUID
    file_id: uuid.UUID
    chunk_type: str
    content: str
    content_hash: str


def build_chunk_text(
    *,
    file_path: str,
    package: str | None,
    parent: str | None,
    qualified_name: str,
    kind: str,
    signature: str | None,
    dependencies: list[str],
    source: str,
) -> str:
    header = [
        f"File: {file_path}",
        f"Package: {package or '<default>'}",
        f"Kind: {kind}",
        f"Symbol: {qualified_name}",
    ]
    if parent:
        header.append(f"Enclosing: {parent}")
    if signature:
        header.append(f"Signature: {signature}")
    if dependencies:
        header.append("Dependencies: " + ", ".join(dependencies[:20]))
    body = source if len(source) <= _MAX_SOURCE_CHARS else source[:_MAX_SOURCE_CHARS]
    return "\n".join(header) + "\nCode:\n" + body


def build_chunks(
    versions: list[SymbolVersionRow],
    graph: RevisionGraph,
) -> list[Chunk]:
    by_id = {v.id: v for v in versions}
    members: dict[uuid.UUID, list[SymbolVersionRow]] = defaultdict(list)
    for v in versions:
        if v.parent_symbol_version_id is not None:
            members[v.parent_symbol_version_id].append(v)
    chunks: list[Chunk] = []
    for v in versions:
        kind = SymbolKind(v.kind)
        if kind not in CHUNK_KINDS or not v.source_text:
            continue
        parent = by_id.get(v.parent_symbol_version_id) if v.parent_symbol_version_id else None
        deps = sorted(
            {
                graph.node(e.target_symbol_version_id).qualified_name
                for e in graph.out_edges(v.id, frozenset({EdgeType.CALLS, EdgeType.USES}))
                if graph.has_node(e.target_symbol_version_id)
            }
        )
        source = (
            v.source_text if kind in {SymbolKind.FUNCTION, SymbolKind.METHOD, SymbolKind.CONSTRUCTOR}
            else _type_outline(v, members[v.id])
        )
        node = graph.node(v.id)
        text = build_chunk_text(
            file_path=node.file_path,
            package=node.package,
            parent=parent.qualified_name if parent else None,
            qualified_name=v.qualified_name,
            kind=v.kind,
            signature=v.signature,
            dependencies=deps,
            source=source,
        )
        chunks.append(
            Chunk(
                symbol_version_id=v.id,
                file_id=v.file_id,
                chunk_type="SYMBOL",
                content=text,
                content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            )
        )
    return chunks


def _type_outline(v: SymbolVersionRow, members: list[SymbolVersionRow]) -> str:
    """Types are summarized by their member signatures rather than full bodies (bounded size)."""
    ordered = sorted(members, key=lambda m: m.start_line)
    lines = [f"{m.kind} {m.signature or m.name}" for m in ordered[:60]]
    header = (v.source_text or "").splitlines()[:3]
    return "\n".join(header + lines)


def persist_chunks(
    session: Session, repository_id: uuid.UUID, revision_id: uuid.UUID, chunks: list[Chunk]
) -> list[CodeChunkRow]:
    rows = [
        CodeChunkRow(
            id=uuid.uuid4(),
            repository_id=repository_id,
            revision_id=revision_id,
            file_id=c.file_id,
            symbol_version_id=c.symbol_version_id,
            chunk_type=c.chunk_type,
            content=c.content,
            content_hash=c.content_hash,
            chunker_version=CHUNKER_VERSION,
            token_estimate=max(1, len(c.content) // 4),
        )
        for c in chunks
    ]
    session.add_all(rows)
    session.flush()
    return rows
