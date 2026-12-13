"""Structure-aware chunking: one chunk per method/constructor/type, with graph-derived metadata."""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from itertools import batched

from sqlalchemy import Uuid, column, select, true, values
from sqlalchemy.orm import Session

from packages.core.enums import EdgeType, SymbolKind
from packages.graph.builder import RevisionGraph
from packages.storage.models.analysis import CodeChunkRow
from packages.storage.models.core import EdgeRow, SymbolVersionRow
from packages.storage.repositories.core import FileStore

CHUNKER_VERSION = "1"
CHUNK_KINDS = {SymbolKind.FUNCTION, SymbolKind.METHOD, SymbolKind.CONSTRUCTOR,
               SymbolKind.CLASS, SymbolKind.INTERFACE, SymbolKind.ENUM}
_MAX_SOURCE_CHARS = 6000
_DEPENDENCIES = frozenset({EdgeType.CALLS, EdgeType.USES})
_SYMBOL_LOOKUP_BATCH = 500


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
    def location(v: SymbolVersionRow) -> tuple[str, str | None]:
        node = graph.node(v.id)
        return node.file_path, node.package

    def dependencies(symbol_id: uuid.UUID) -> list[str]:
        return sorted({
            graph.node(e.target_symbol_version_id).qualified_name
            for e in graph.out_edges(symbol_id, _DEPENDENCIES)
            if graph.has_node(e.target_symbol_version_id)
        })

    return _build_chunks(versions, location, dependencies)


def chunk_batches(session: Session, revision_id: uuid.UUID, batch_files: int) -> Iterator[tuple[int, list[Chunk]]]:
    for files, versions in FileStore(session).with_symbols_in_batches(revision_id, batch_files):
        locations = {f.id: (f.path, f.package) for f in files}
        dependencies = _dependency_names(
            session, revision_id, (v.id for v in versions if v.kind in CHUNK_KINDS and v.source_text)
        )
        yield len(files), _build_chunks(
            versions,
            lambda v, locations=locations: locations[v.file_id],
            lambda symbol_id, dependencies=dependencies: sorted(dependencies.get(symbol_id, ())),
        )


def _dependency_names(
    session: Session, revision_id: uuid.UUID, symbols: Iterator[uuid.UUID]
) -> dict[uuid.UUID, set[str]]:
    names: dict[uuid.UUID, set[str]] = defaultdict(set)
    edge_filter = (EdgeRow.revision_id == revision_id, EdgeRow.edge_type.in_(_DEPENDENCIES))
    for batch in batched(symbols, _SYMBOL_LOOKUP_BATCH):
        if session.get_bind().dialect.name == "postgresql":
            sources = values(column("id", Uuid), name="sources").data([(key,) for key in batch])
            # Keep each probe anchored to (revision_id, source_symbol_version_id).
            # A revision-wide join can repeatedly scan millions of uncommitted edges.
            targets = (
                select(EdgeRow.target_symbol_version_id)
                .where(*edge_filter, EdgeRow.source_symbol_version_id == sources.c.id)
                .distinct()
                .lateral()
            )
            pairs = select(sources.c.id, targets.c.target_symbol_version_id).select_from(sources.join(targets, true()))
        else:
            pairs = (
                select(EdgeRow.source_symbol_version_id, EdgeRow.target_symbol_version_id)
                .where(*edge_filter, EdgeRow.source_symbol_version_id.in_(batch))
                .distinct()
            )
        by_target: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
        for source, target in session.execute(pairs.execution_options(yield_per=2000)):
            by_target[target].add(source)
        for targets_batch in batched(by_target, _SYMBOL_LOOKUP_BATCH):
            stmt = select(SymbolVersionRow.id, SymbolVersionRow.qualified_name, SymbolVersionRow.revision_id).where(
                SymbolVersionRow.id.in_(targets_batch)
            )
            for target_id, name, target_revision in session.execute(stmt):
                if target_revision == revision_id:
                    for source_id in by_target[target_id]:
                        names[source_id].add(name)
    return names


def _build_chunks(
    versions: Sequence[SymbolVersionRow],
    location: Callable[[SymbolVersionRow], tuple[str, str | None]],
    dependencies: Callable[[uuid.UUID], list[str]],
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
        source = (
            v.source_text if kind in {SymbolKind.FUNCTION, SymbolKind.METHOD, SymbolKind.CONSTRUCTOR}
            else _type_outline(v, members[v.id])
        )
        path, package = location(v)
        text = build_chunk_text(
            file_path=path,
            package=package,
            parent=parent.qualified_name if parent else None,
            qualified_name=v.qualified_name,
            kind=v.kind,
            signature=v.signature,
            dependencies=dependencies(v.id),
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
    ordered = sorted(members, key=lambda m: (m.start_line, m.start_column, m.qualified_name, m.kind))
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
