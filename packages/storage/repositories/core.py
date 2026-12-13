"""Data-access objects. All queries are repository- and/or revision-scoped."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from itertools import batched

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from sqlalchemy import Row, Select, Table, case, delete, func, insert, or_, select, update
from sqlalchemy.orm import Session, load_only

from packages.core.enums import (
    AnalysisRunStatus,
    AnalysisStage,
    EdgeType,
    ResolutionStatus,
    RevisionState,
    SymbolKind,
)
from packages.core.exceptions import (
    RepositoryNotFoundError,
    RevisionNotFoundError,
    SymbolNotFoundError,
)
from packages.core.models.graph import GraphEdge, GraphNode
from packages.storage.models.base import utcnow
from packages.storage.models.core import (
    AnalysisRunRow,
    EdgeRow,
    FileRow,
    RepositoryRow,
    RevisionRow,
    SymbolReferenceRow,
    SymbolRow,
    SymbolVersionRow,
)
from packages.storage.models.llm import LLMRequestLogRow


def to_graph_node(sv: SymbolVersionRow, file_path: str, package: str | None = None) -> GraphNode:
    return GraphNode(
        symbol_version_id=sv.id,
        symbol_id=sv.symbol_id,
        name=sv.name,
        qualified_name=sv.qualified_name,
        kind=SymbolKind(sv.kind),
        file_path=file_path,
        start_line=sv.start_line,
        end_line=sv.end_line,
        parent_symbol_version_id=sv.parent_symbol_version_id,
        package=package,
        signature=sv.signature,
    )


def to_graph_edge(
    edge: EdgeRow, file_path: str | None, start_line: int | None, end_line: int | None
) -> GraphEdge:
    return GraphEdge(
        edge_id=edge.id,
        source_symbol_version_id=edge.source_symbol_version_id,
        target_symbol_version_id=edge.target_symbol_version_id,
        edge_type=EdgeType(edge.edge_type),
        resolution_status=ResolutionStatus(edge.resolution_status),
        confidence=edge.confidence,
        reference_id=edge.reference_id,
        file_path=file_path,
        start_line=start_line,
        end_line=end_line,
    )


class RepositoryStore:
    def __init__(self, session: Session) -> None:
        self.s = session

    def create(
        self,
        name: str,
        *,
        remote_url: str | None = None,
        default_branch: str | None = None,
        local_path: str | None = None,
        metadata: dict | None = None,
    ) -> RepositoryRow:
        row = RepositoryRow(
            name=name,
            remote_url=remote_url,
            default_branch=default_branch,
            local_path=local_path,
            metadata_=metadata,
        )
        self.s.add(row)
        self.s.flush()
        return row

    def get(self, repository_id: uuid.UUID) -> RepositoryRow:
        row = self.s.get(RepositoryRow, repository_id)
        if row is None:
            raise RepositoryNotFoundError(f"repository {repository_id} not found")
        return row

    def lock(self, repository_id: uuid.UUID) -> None:
        # PostgreSQL: serialize repository updates without blocking inserts that reference it.
        stmt = select(RepositoryRow.id).where(RepositoryRow.id == repository_id).with_for_update(key_share=True)
        if self.s.scalar(stmt) is None:
            raise RepositoryNotFoundError(f"repository {repository_id} not found")

    def find_by_local_path(self, local_path: str, *, folders: tuple[str, ...] = ()) -> RepositoryRow | None:
        rows = self.s.scalars(select(RepositoryRow).where(RepositoryRow.local_path == local_path))
        return next((row for row in rows if tuple((row.metadata_ or {}).get("scan_folders", ())) == folders), None)

    def delete_index(self, repository_id: uuid.UUID) -> None:
        self.s.execute(delete(LLMRequestLogRow).where(LLMRequestLogRow.repository_id == repository_id))
        self.s.execute(delete(RepositoryRow).where(RepositoryRow.id == repository_id))

    def list(self, *, limit: int = 100, offset: int = 0) -> Sequence[RepositoryRow]:
        stmt = select(RepositoryRow).order_by(RepositoryRow.created_at).limit(limit).offset(offset)
        return self.s.scalars(stmt).all()


class RevisionStore:
    def __init__(self, session: Session) -> None:
        self.s = session

    def create(
        self,
        repository_id: uuid.UUID,
        *,
        commit_sha: str | None,
        branch_name: str | None,
        analysis_run_id: uuid.UUID | None,
    ) -> RevisionRow:
        row = RevisionRow(
            repository_id=repository_id,
            commit_sha=commit_sha,
            branch_name=branch_name,
            state=RevisionState.BUILDING,
            analysis_run_id=analysis_run_id,
        )
        self.s.add(row)
        self.s.flush()
        return row

    def get(self, revision_id: uuid.UUID) -> RevisionRow:
        row = self.s.get(RevisionRow, revision_id)
        if row is None:
            raise RevisionNotFoundError(f"revision {revision_id} not found")
        return row

    def get_for_repository(self, repository_id: uuid.UUID, revision_id: uuid.UUID) -> RevisionRow:
        row = self.get(revision_id)
        if row.repository_id != repository_id:
            raise RevisionNotFoundError(f"revision {revision_id} does not belong to repository")
        return row

    def get_active(self, repository_id: uuid.UUID) -> RevisionRow | None:
        stmt = (
            select(RevisionRow)
            .where(RevisionRow.repository_id == repository_id, RevisionRow.state == RevisionState.ACTIVE)
            .order_by(RevisionRow.created_at.desc())
        )
        return self.s.scalars(stmt).first()

    def resolve(self, repository_id: uuid.UUID, revision_id: uuid.UUID | None) -> RevisionRow:
        """Explicit revision when given, otherwise the active one."""
        if revision_id is not None:
            return self.get_for_repository(repository_id, revision_id)
        active = self.get_active(repository_id)
        if active is None:
            raise RevisionNotFoundError(f"repository {repository_id} has no active revision")
        return active

    def list(self, repository_id: uuid.UUID, *, limit: int = 100) -> Sequence[RevisionRow]:
        stmt = (
            select(RevisionRow)
            .where(RevisionRow.repository_id == repository_id)
            .order_by(RevisionRow.created_at.desc())
            .limit(limit)
        )
        return self.s.scalars(stmt).all()

    def publish(self, revision: RevisionRow) -> None:
        """Atomically supersede the previous ACTIVE revision and activate this one."""
        RepositoryStore(self.s).lock(revision.repository_id)
        self.s.execute(
            update(RevisionRow)
            .where(
                RevisionRow.repository_id == revision.repository_id,
                RevisionRow.state == RevisionState.ACTIVE,
                RevisionRow.id != revision.id,
            )
            .values(state=RevisionState.SUPERSEDED)
        )
        revision.state = RevisionState.ACTIVE
        revision.completed_at = utcnow()
        self.s.flush()

    def mark_failed(self, revision: RevisionRow) -> None:
        revision.state = RevisionState.FAILED
        revision.completed_at = utcnow()
        self.s.flush()


class AnalysisRunStore:
    def __init__(self, session: Session) -> None:
        self.s = session

    def create(self, repository_id: uuid.UUID, *, selection: dict[str, list[str]] | None = None) -> AnalysisRunRow:
        row = AnalysisRunRow(repository_id=repository_id, status=AnalysisRunStatus.QUEUED, selection=selection)
        self.s.add(row)
        self.s.flush()
        return row

    def get(self, run_id: uuid.UUID) -> AnalysisRunRow | None:
        return self.s.get(AnalysisRunRow, run_id)

    def pending(self, repository_id: uuid.UUID) -> uuid.UUID | None:
        stmt = select(AnalysisRunRow.id).where(
            AnalysisRunRow.repository_id == repository_id,
            AnalysisRunRow.status.in_((AnalysisRunStatus.QUEUED, AnalysisRunStatus.RUNNING)),
        )
        return self.s.scalar(stmt.limit(1))

    def claim(self, run_id: uuid.UUID) -> AnalysisRunRow | None:
        stmt = (
            update(AnalysisRunRow)
            .where(AnalysisRunRow.id == run_id, AnalysisRunRow.status == AnalysisRunStatus.QUEUED)
            .values(status=AnalysisRunStatus.RUNNING, stage=AnalysisStage.DISCOVERY, started_at=utcnow())
            .returning(AnalysisRunRow)
        )
        return self.s.scalar(stmt)

    def start(self, run: AnalysisRunRow, stage: AnalysisStage) -> None:
        run.status = AnalysisRunStatus.RUNNING
        run.stage = stage
        run.started_at = run.started_at or utcnow()
        self.s.flush()

    def set_stage(self, run: AnalysisRunRow, stage: AnalysisStage) -> None:
        run.stage = stage
        self.s.flush()

    def succeed(self, run: AnalysisRunRow, stats: dict) -> None:
        run.status = AnalysisRunStatus.SUCCEEDED
        run.stats = stats
        run.completed_at = utcnow()
        self.s.flush()

    def fail(self, run: AnalysisRunRow, code: str, message: str, stats: dict | None = None) -> None:
        run.status = AnalysisRunStatus.FAILED
        run.error_code = code
        run.error_message = message[:2000]
        run.stats = stats
        run.completed_at = utcnow()
        self.s.flush()

    def list(self, repository_id: uuid.UUID, *, limit: int = 50) -> Sequence[AnalysisRunRow]:
        stmt = (
            select(AnalysisRunRow)
            .where(AnalysisRunRow.repository_id == repository_id)
            .order_by(AnalysisRunRow.created_at.desc())
            .limit(limit)
        )
        return self.s.scalars(stmt).all()


class FileStore:
    def __init__(self, session: Session) -> None:
        self.s = session

    def add_all(self, rows: Iterable[FileRow]) -> None:
        self.s.add_all(list(rows))
        self.s.flush()

    def get(self, file_id: uuid.UUID) -> FileRow | None:
        return self.s.get(FileRow, file_id)

    def get_by_path(self, revision_id: uuid.UUID, path: str) -> FileRow | None:
        return self.s.scalar(select(FileRow).where(FileRow.revision_id == revision_id, FileRow.path == path))

    def list(self, revision_id: uuid.UUID) -> Sequence[FileRow]:
        return self.s.scalars(select(FileRow).where(FileRow.revision_id == revision_id).order_by(FileRow.path)).all()

    def snapshot_metadata(
        self, revision_id: uuid.UUID,
    ) -> Sequence[tuple[uuid.UUID, str, str, int, str, bool]]:
        stmt = select(
            FileRow.id, FileRow.path, FileRow.language, FileRow.size_bytes, FileRow.content_hash,
            FileRow.content.is_not(None),
        ).where(FileRow.revision_id == revision_id)
        return [
            (file_id, path, language, size, digest, has_content)
            for file_id, path, language, size, digest, has_content in self.s.execute(stmt)
        ]

    def source_contents(self, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, str | None]:
        stmt = select(FileRow.id, FileRow.content).where(FileRow.id.in_(ids))
        return {file_id: content for file_id, content in self.s.execute(stmt)}

    def with_symbols_in_batches(
        self, revision_id: uuid.UUID, batch_size: int
    ) -> Iterator[tuple[Sequence[FileRow], Sequence[SymbolVersionRow]]]:
        stmt = (
            select(FileRow)
            .options(load_only(FileRow.path, FileRow.package, FileRow.parse_status, FileRow.diagnostics))
            .where(FileRow.revision_id == revision_id)
            .order_by(FileRow.path)
            .limit(batch_size)
        )
        after: str | None = None
        while True:
            files = self.s.scalars(stmt if after is None else stmt.where(FileRow.path > after)).all()
            if not files:
                return
            symbols = self.s.scalars(
                select(SymbolVersionRow)
                .where(SymbolVersionRow.revision_id == revision_id, SymbolVersionRow.file_id.in_([f.id for f in files]))
            ).all()
            yield files, symbols
            after = files[-1].path

    def path_map(self, revision_id: uuid.UUID) -> dict[uuid.UUID, str]:
        rows = self.s.execute(select(FileRow.id, FileRow.path).where(FileRow.revision_id == revision_id))
        return dict(rows.all())

    def package_map(self, revision_id: uuid.UUID) -> dict[uuid.UUID, str | None]:
        rows = self.s.execute(select(FileRow.id, FileRow.package).where(FileRow.revision_id == revision_id))
        return dict(rows.all())

    def hash_map(self, revision_id: uuid.UUID) -> dict[str, str]:
        rows = self.s.execute(select(FileRow.path, FileRow.content_hash).where(FileRow.revision_id == revision_id))
        return dict(rows.all())


class SymbolStore:
    def __init__(self, session: Session) -> None:
        self.s = session

    def get_or_create_symbols(
        self, repository_id: uuid.UUID, language: str, wanted: dict[str, SymbolKind]
    ) -> dict[str, SymbolRow]:
        """Return SymbolRow per stable_key, creating missing identities."""
        keys = list(wanted)
        existing: dict[str, SymbolRow] = {}
        for chunk_start in range(0, len(keys), 500):
            chunk = keys[chunk_start : chunk_start + 500]
            rows = self.s.scalars(
                select(SymbolRow).where(SymbolRow.repository_id == repository_id, SymbolRow.stable_key.in_(chunk))
            ).all()
            existing.update({r.stable_key: r for r in rows})
        new_rows = [
            SymbolRow(id=uuid.uuid4(), repository_id=repository_id, language=language, kind=kind, stable_key=key)
            for key, kind in wanted.items()
            if key not in existing
        ]
        if new_rows:
            _persist_symbol_rows(self.s, SymbolRow, new_rows)
            existing.update({r.stable_key: r for r in new_rows})
        return existing

    def add_versions(self, rows: Iterable[SymbolVersionRow]) -> None:
        _persist_symbol_rows(self.s, SymbolVersionRow, list(rows))

    def get_version(self, symbol_version_id: uuid.UUID) -> SymbolVersionRow:
        row = self.s.get(SymbolVersionRow, symbol_version_id)
        if row is None:
            raise SymbolNotFoundError(f"symbol version {symbol_version_id} not found")
        return row

    def get_version_by_symbol(self, revision_id: uuid.UUID, symbol_id: uuid.UUID) -> SymbolVersionRow | None:
        return self.s.scalar(
            select(SymbolVersionRow).where(
                SymbolVersionRow.revision_id == revision_id, SymbolVersionRow.symbol_id == symbol_id
            )
        )

    def resolve_in_revision(self, revision_id: uuid.UUID, symbol_or_version_id: uuid.UUID) -> SymbolVersionRow:
        """Accept either a stable symbol id or a symbol-version id; scope to the revision."""
        row = self.get_version_by_symbol(revision_id, symbol_or_version_id)
        if row is None:
            row = self.s.get(SymbolVersionRow, symbol_or_version_id)
            if row is None or row.revision_id != revision_id:
                raise SymbolNotFoundError(f"symbol {symbol_or_version_id} not found in revision {revision_id}")
        return row

    def find_by_qualified_name(self, revision_id: uuid.UUID, qualified_name: str) -> Sequence[SymbolVersionRow]:
        return self.s.scalars(
            select(SymbolVersionRow).where(
                SymbolVersionRow.revision_id == revision_id,
                SymbolVersionRow.qualified_name == qualified_name,
            )
        ).all()

    def search(
        self,
        revision_id: uuid.UUID,
        *,
        query: str | None = None,
        kinds: Sequence[SymbolKind] | None = None,
        file_path: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[Sequence[SymbolVersionRow], int]:
        stmt = self._matching_names(revision_id, query)
        if kinds:
            stmt = stmt.where(SymbolVersionRow.kind.in_([k.value for k in kinds]))
        if file_path:
            stmt = stmt.join(FileRow, FileRow.id == SymbolVersionRow.file_id).where(FileRow.path == file_path)
        total = self.s.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = self.s.scalars(stmt.order_by(SymbolVersionRow.qualified_name).limit(limit).offset(offset)).all()
        return rows, total

    def suggest(self, revision_id: uuid.UUID, query: str | None) -> Sequence[SymbolVersionRow]:
        kinds = (
            (SymbolKind.CLASS, SymbolKind.INTERFACE, SymbolKind.ENUM, SymbolKind.METHOD, SymbolKind.CONSTRUCTOR,
             SymbolKind.FUNCTION)
            if query else (SymbolKind.CLASS, SymbolKind.INTERFACE, SymbolKind.ENUM)
        )
        stmt = self._matching_names(revision_id, query).where(SymbolVersionRow.kind.in_([k.value for k in kinds]))
        return self.s.scalars(stmt.order_by(SymbolVersionRow.qualified_name, SymbolVersionRow.id).limit(8)).all()

    @staticmethod
    def _matching_names(revision_id: uuid.UUID, query: str | None) -> Select[tuple[SymbolVersionRow]]:
        stmt = select(SymbolVersionRow).where(SymbolVersionRow.revision_id == revision_id)
        if not query:
            return stmt
        pattern = f"%{_escape_like(query)}%"
        return stmt.where(
            or_(
                SymbolVersionRow.qualified_name.ilike(pattern, escape="\\"),
                SymbolVersionRow.name.ilike(pattern, escape="\\"),
            )
        )

    def list_versions(self, revision_id: uuid.UUID) -> Sequence[SymbolVersionRow]:
        return self.s.scalars(select(SymbolVersionRow).where(SymbolVersionRow.revision_id == revision_id)).all()

    def children(self, parent_symbol_version_id: uuid.UUID) -> Sequence[SymbolVersionRow]:
        return self.s.scalars(
            select(SymbolVersionRow)
            .where(SymbolVersionRow.parent_symbol_version_id == parent_symbol_version_id)
            .order_by(SymbolVersionRow.start_line)
        ).all()

    def count_by_kind(self, revision_id: uuid.UUID) -> dict[str, int]:
        rows = self.s.execute(
            select(SymbolVersionRow.kind, func.count())
            .where(SymbolVersionRow.revision_id == revision_id)
            .group_by(SymbolVersionRow.kind)
        )
        return dict(rows.all())


class ReferenceStore:
    def __init__(self, session: Session) -> None:
        self.s = session

    def insert_many(self, rows: Sequence[Mapping[str, object]]) -> None:
        _insert_graph_batch(self.s, SymbolReferenceRow, rows)

    def list(self, revision_id: uuid.UUID) -> Sequence[SymbolReferenceRow]:
        return self.s.scalars(select(SymbolReferenceRow).where(SymbolReferenceRow.revision_id == revision_id)).all()

    def for_source(self, revision_id: uuid.UUID, source_symbol_version_id: uuid.UUID) -> Sequence[SymbolReferenceRow]:
        return self.s.scalars(
            select(SymbolReferenceRow)
            .where(
                SymbolReferenceRow.revision_id == revision_id,
                SymbolReferenceRow.source_symbol_version_id == source_symbol_version_id,
            )
            .order_by(SymbolReferenceRow.start_line)
        ).all()

    def status_counts(
        self, revision_id: uuid.UUID, *, source_symbol_version_id: uuid.UUID | None = None,
    ) -> dict[str, int]:
        stmt = select(SymbolReferenceRow.resolution_status, func.count()).where(
            SymbolReferenceRow.revision_id == revision_id
        )
        if source_symbol_version_id is not None:
            stmt = stmt.where(SymbolReferenceRow.source_symbol_version_id == source_symbol_version_id)
        rows = self.s.execute(stmt.group_by(SymbolReferenceRow.resolution_status))
        return dict(rows.all())

    def by_ids(self, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, SymbolReferenceRow]:
        refs: dict[uuid.UUID, SymbolReferenceRow] = {}
        for batch in batched(dict.fromkeys(ids), 500):
            rows = self.s.scalars(select(SymbolReferenceRow).where(SymbolReferenceRow.id.in_(batch)))
            refs.update((row.id, row) for row in rows)
        return refs


class EdgeStore:
    def __init__(self, session: Session) -> None:
        self.s = session

    def insert_many(self, rows: Sequence[Mapping[str, object]]) -> None:
        _insert_graph_batch(self.s, EdgeRow, rows)

    def list(self, revision_id: uuid.UUID) -> Sequence[EdgeRow]:
        return self.s.scalars(select(EdgeRow).where(EdgeRow.revision_id == revision_id)).all()

    def with_locations(
        self, revision_id: uuid.UUID
    ) -> Iterable[Row[tuple[EdgeRow, uuid.UUID | None, int | None, int | None]]]:
        # Join on the primary key even before PostgreSQL has statistics for a new revision.
        same_revision = SymbolReferenceRow.revision_id == EdgeRow.revision_id
        stmt = (
            select(
                EdgeRow,
                case((same_revision, SymbolReferenceRow.file_id)),
                case((same_revision, SymbolReferenceRow.start_line)),
                case((same_revision, SymbolReferenceRow.end_line)),
            )
            .outerjoin(SymbolReferenceRow, SymbolReferenceRow.id == EdgeRow.reference_id)
            .where(EdgeRow.revision_id == revision_id)
            .execution_options(yield_per=2000)
        )
        return self.s.execute(stmt)

    def count_by_type(self, revision_id: uuid.UUID) -> dict[str, int]:
        rows = self.s.execute(
            select(EdgeRow.edge_type, func.count())
            .where(EdgeRow.revision_id == revision_id)
            .group_by(EdgeRow.edge_type)
        )
        return dict(rows.all())


def _insert_graph_batch(
    session: Session, model: type[SymbolReferenceRow] | type[EdgeRow], rows: Sequence[Mapping[str, object]]
) -> None:
    if not rows:
        return
    connection = session.connection()
    driver = connection.connection.driver_connection
    if not isinstance(driver, psycopg.Connection):
        session.execute(insert(model), rows, execution_options={"render_nulls": True}).close()
        return

    json_key = "metadata_" if model is EdgeRow else "evidence"
    keys = tuple(key for key in rows[0] if key not in {"id", json_key})
    columns = ("id", "created_at", *keys, "metadata" if model is EdgeRow else "evidence")
    _copy_rows(
        session, driver, model.__table__, columns,
        ((row["id"] if "id" in row else uuid.uuid4(), utcnow(),
          *(row[key] for key in keys), Jsonb(row[json_key])) for row in rows),
    )


def _persist_symbol_rows(
    session: Session, model: type[SymbolRow] | type[SymbolVersionRow], rows: Sequence[SymbolRow | SymbolVersionRow]
) -> None:
    if not rows:
        return
    driver = session.connection().connection.driver_connection
    if not isinstance(driver, psycopg.Connection):
        session.add_all(rows)
        session.flush()
        return

    attrs = [attr for attr in model.__mapper__.column_attrs if attr.key != "created_at"]

    def values(row: SymbolRow | SymbolVersionRow) -> tuple[object, ...]:
        return (utcnow(), *(Jsonb(getattr(row, attr.key)) if attr.key == "metadata_" else getattr(row, attr.key)
                            for attr in attrs))

    columns = ("created_at", *(attr.columns[0].name for attr in attrs))
    _copy_rows(session, driver, model.__table__, columns, (values(row) for row in rows))


def _copy_rows(
    session: Session, driver: psycopg.Connection, table: Table, columns: Sequence[str],
    rows: Iterable[tuple[object, ...]],
) -> None:
    schema = session.connection().schema_for_object(table)
    target = sql.Identifier(schema, table.name) if schema is not None else sql.Identifier(table.name)
    statement = sql.SQL("COPY {} ({}) FROM STDIN").format(target, sql.SQL(", ").join(map(sql.Identifier, columns)))
    # Use the session's connection so COPY and revision publication roll back together.
    with driver.cursor() as cursor, cursor.copy(statement) as copy:
        for row in rows:
            copy.write_row(row)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
