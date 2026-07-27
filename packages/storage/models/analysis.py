"""Tables for retrieval (chunks, embeddings), static analysis (findings), Git intelligence."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from packages.storage.models.base import Base, CreatedAtMixin, JSONType, UUIDPrimaryKeyMixin


class CodeChunkRow(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "code_chunks"
    __table_args__ = (
        UniqueConstraint("revision_id", "symbol_version_id", "chunk_type"),
        Index("ix_code_chunks_revision", "revision_id"),
        Index("ix_code_chunks_content_hash", "repository_id", "content_hash"),
    )

    repository_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    revision_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("revisions.id", ondelete="CASCADE"), nullable=False)
    file_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("files.id", ondelete="CASCADE"), nullable=False)
    symbol_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("symbol_versions.id", ondelete="CASCADE"), nullable=False
    )
    chunk_type: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    chunker_version: Mapped[str] = mapped_column(String(16), nullable=False)
    token_estimate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class EmbeddingRow(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Vectors are stored as JSON arrays for portability; a pgvector column can be added by a
    later migration without changing the model contract (see ADR-0006)."""

    __tablename__ = "embeddings"
    __table_args__ = (
        UniqueConstraint("code_chunk_id", "embedding_model"),
        Index("ix_embeddings_revision_model", "revision_id", "embedding_model"),
        Index("ix_embeddings_repo_hash_model", "repository_id", "content_hash", "embedding_model"),
    )

    code_chunk_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("code_chunks.id", ondelete="CASCADE"), nullable=False
    )
    repository_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    revision_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("revisions.id", ondelete="CASCADE"), nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(128), nullable=False)
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    vector: Mapped[list] = mapped_column(JSONType, nullable=False)


class FindingRow(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "findings"
    __table_args__ = (
        Index("ix_findings_revision", "revision_id"),
        Index("ix_findings_revision_symbol", "revision_id", "symbol_version_id"),
    )

    repository_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    revision_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("revisions.id", ondelete="CASCADE"), nullable=False)
    file_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("files.id", ondelete="CASCADE"))
    symbol_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("symbol_versions.id", ondelete="CASCADE")
    )
    source: Mapped[str] = mapped_column(String(32), nullable=False)  # STATIC_ANALYZER | CUSTOM_RULE | AI_REVIEW
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_version: Mapped[str] = mapped_column(String(32), nullable=False)
    rule_id: Mapped[str] = mapped_column(String(128), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    file_path: Mapped[str] = mapped_column(String(2048), nullable=False)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence: Mapped[dict | None] = mapped_column(JSONType)
    confidence: Mapped[float | None] = mapped_column(Float)
    suggestion: Mapped[str | None] = mapped_column(Text)


class GitCommitRow(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "git_commits"
    __table_args__ = (
        UniqueConstraint("repository_id", "commit_sha"),
        Index("ix_git_commits_repository_time", "repository_id", "committed_at"),
    )

    repository_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    commit_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_shas: Mapped[list | None] = mapped_column(JSONType)
    author_name: Mapped[str | None] = mapped_column(String(255))
    author_email_hash: Mapped[str | None] = mapped_column(String(64))  # sha256; raw email is not stored
    committed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    message_subject: Mapped[str] = mapped_column(String(512), nullable=False)
    files_changed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    insertions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deletions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class GitFileChangeRow(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "git_file_changes"
    __table_args__ = (
        Index("ix_git_file_changes_repo_path", "repository_id", "path"),
        Index("ix_git_file_changes_commit", "commit_id"),
    )

    repository_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    commit_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("git_commits.id", ondelete="CASCADE"), nullable=False)
    path: Mapped[str] = mapped_column(String(2048), nullable=False)
    old_path: Mapped[str | None] = mapped_column(String(2048))
    change_type: Mapped[str] = mapped_column(String(16), nullable=False)  # ADDED | MODIFIED | DELETED | RENAMED
    insertions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deletions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
