"""Core CCIM tables: repositories, revisions, analysis runs, files, symbols, references, edges."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from packages.storage.models.base import Base, CreatedAtMixin, JSONType, UUIDPrimaryKeyMixin, utcnow


class RepositoryRow(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "repositories"

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    remote_url: Mapped[str | None] = mapped_column(String(1024))
    default_branch: Mapped[str | None] = mapped_column(String(255))
    local_path: Mapped[str | None] = mapped_column(String(2048))  # dev-only rescans; not canonical
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )
    metadata_: Mapped[dict | None] = mapped_column("metadata", JSONType)

    revisions: Mapped[list[RevisionRow]] = relationship(back_populates="repository")


class RevisionRow(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "revisions"
    __table_args__ = (Index("ix_revisions_repository_state", "repository_id", "state"),)

    repository_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    branch_name: Mapped[str | None] = mapped_column(String(255))
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    analysis_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)

    repository: Mapped[RepositoryRow] = relationship(back_populates="revisions")


class AnalysisRunRow(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "analysis_runs"
    __table_args__ = (Index("ix_analysis_runs_repository_status", "repository_id", "status"),)

    repository_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    revision_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("revisions.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    stage: Mapped[str | None] = mapped_column(String(32))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    stats: Mapped[dict | None] = mapped_column(JSONType)
    selection: Mapped[dict[str, list[str]] | None] = mapped_column(JSONType)


class FileRow(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "files"
    __table_args__ = (
        UniqueConstraint("revision_id", "path"),
        Index("ix_files_repository_revision", "repository_id", "revision_id"),
    )

    repository_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    revision_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("revisions.id", ondelete="CASCADE"), nullable=False)
    path: Mapped[str] = mapped_column(String(2048), nullable=False)
    language: Mapped[str] = mapped_column(String(32), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    line_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    parse_status: Mapped[str] = mapped_column(String(16), nullable=False)
    package: Mapped[str | None] = mapped_column(String(1024))
    content: Mapped[str | None] = mapped_column(Text)  # bounded by MAX_FILE_SIZE_BYTES
    diagnostics: Mapped[list | None] = mapped_column(JSONType)


class SymbolRow(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Logical identity across revisions (best effort: language + kind + qualified name)."""

    __tablename__ = "symbols"
    __table_args__ = (UniqueConstraint("repository_id", "stable_key"),)

    repository_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    language: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    stable_key: Mapped[str] = mapped_column(String(2048), nullable=False)


class SymbolVersionRow(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "symbol_versions"
    __table_args__ = (
        UniqueConstraint("revision_id", "symbol_id"),
        Index("ix_symbol_versions_revision_qualified", "revision_id", "qualified_name"),
        Index("ix_symbol_versions_revision_kind", "revision_id", "kind"),
        Index("ix_symbol_versions_revision_name", "revision_id", "name"),
        Index("ix_symbol_versions_file", "file_id"),
    )

    symbol_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("symbols.id", ondelete="CASCADE"), nullable=False)
    revision_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("revisions.id", ondelete="CASCADE"), nullable=False)
    file_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("files.id", ondelete="CASCADE"), nullable=False)
    parent_symbol_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("symbol_versions.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(512), nullable=False)
    qualified_name: Mapped[str] = mapped_column(String(2048), nullable=False)
    signature: Mapped[str | None] = mapped_column(String(2048))
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    visibility: Mapped[str | None] = mapped_column(String(32))
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    start_column: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    end_column: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_hash: Mapped[str | None] = mapped_column(String(64))
    source_text: Mapped[str | None] = mapped_column(Text)
    metadata_: Mapped[dict | None] = mapped_column("metadata", JSONType)

    file: Mapped[FileRow] = relationship()


class SymbolReferenceRow(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """`references` is a reserved word in SQL, hence the table name."""

    __tablename__ = "symbol_references"
    __table_args__ = (
        Index("ix_symbol_references_revision_source", "revision_id", "source_symbol_version_id"),
        Index("ix_symbol_references_revision_status", "revision_id", "resolution_status"),
    )

    revision_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("revisions.id", ondelete="CASCADE"), nullable=False)
    file_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("files.id", ondelete="CASCADE"), nullable=False)
    source_symbol_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("symbol_versions.id", ondelete="CASCADE")
    )
    target_symbol_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("symbol_versions.id", ondelete="SET NULL")
    )
    reference_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    resolution_status: Mapped[str] = mapped_column(String(32), nullable=False)
    confidence: Mapped[float | None] = mapped_column(Float)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    start_column: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    end_column: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    resolver_name: Mapped[str | None] = mapped_column(String(64))
    resolver_version: Mapped[str | None] = mapped_column(String(32))
    evidence: Mapped[dict | None] = mapped_column(JSONType)


class EdgeRow(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "edges"
    __table_args__ = (
        Index("ix_edges_revision_source", "revision_id", "source_symbol_version_id"),
        Index("ix_edges_revision_target", "revision_id", "target_symbol_version_id"),
        Index("ix_edges_revision_type", "revision_id", "edge_type"),
    )

    revision_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("revisions.id", ondelete="CASCADE"), nullable=False)
    source_symbol_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("symbol_versions.id", ondelete="CASCADE"), nullable=False
    )
    target_symbol_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("symbol_versions.id", ondelete="CASCADE"), nullable=False
    )
    edge_type: Mapped[str] = mapped_column(String(32), nullable=False)
    resolution_status: Mapped[str] = mapped_column(String(32), nullable=False)
    confidence: Mapped[float | None] = mapped_column(Float)
    reference_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("symbol_references.id", ondelete="SET NULL")
    )
    metadata_: Mapped[dict | None] = mapped_column("metadata", JSONType)
