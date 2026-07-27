"""llm telemetry, chunks, embeddings, findings, git history

Revision ID: 0002_analysis_tables
Revises: 0001_initial
Create Date: 2026-11-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002_analysis_tables"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _ts() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False)


def _fk(name: str, target: str, *, nullable: bool = False, ondelete: str = "CASCADE") -> sa.Column:
    return sa.Column(name, sa.Uuid(), sa.ForeignKey(target, ondelete=ondelete), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "llm_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("repository_id", sa.Uuid()),
        sa.Column("revision_id", sa.Uuid()),
        sa.Column("answer_id", sa.Uuid(), nullable=False),
        sa.Column("task_type", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(64)),
        sa.Column("model", sa.String(128)),
        sa.Column("prompt_version", sa.String(128)),
        sa.Column("retrieval_strategy_version", sa.String(64)),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("error_code", sa.String(64)),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("provider_latency_ms", sa.Integer()),
        sa.Column("total_latency_ms", sa.Integer()),
        sa.Column("evidence_items", sa.Integer()),
        sa.Column("tool_calls", sa.Integer()),
        sa.Column("retries", sa.Integer()),
        sa.Column("validation", JSONType),
        sa.Column("stage_timings_ms", JSONType),
        _ts(),
    )
    op.create_index("ix_llm_requests_repository_created", "llm_requests", ["repository_id", "created_at"])

    op.create_table(
        "code_chunks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _fk("repository_id", "repositories.id"),
        _fk("revision_id", "revisions.id"),
        _fk("file_id", "files.id"),
        _fk("symbol_version_id", "symbol_versions.id"),
        sa.Column("chunk_type", sa.String(32), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("chunker_version", sa.String(16), nullable=False),
        sa.Column("token_estimate", sa.Integer(), nullable=False),
        _ts(),
        sa.UniqueConstraint(
            "revision_id",
            "symbol_version_id",
            "chunk_type",
            name="uq_code_chunks_revision_id_symbol_version_id_chunk_type",
        ),
    )
    op.create_index("ix_code_chunks_revision", "code_chunks", ["revision_id"])
    op.create_index("ix_code_chunks_content_hash", "code_chunks", ["repository_id", "content_hash"])

    op.create_table(
        "embeddings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _fk("code_chunk_id", "code_chunks.id"),
        _fk("repository_id", "repositories.id"),
        _fk("revision_id", "revisions.id"),
        sa.Column("embedding_model", sa.String(128), nullable=False),
        sa.Column("dimensions", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("vector", JSONType, nullable=False),
        _ts(),
        sa.UniqueConstraint("code_chunk_id", "embedding_model", name="uq_embeddings_code_chunk_id_embedding_model"),
    )
    op.create_index("ix_embeddings_revision_model", "embeddings", ["revision_id", "embedding_model"])
    op.create_index("ix_embeddings_repo_hash_model", "embeddings", ["repository_id", "content_hash", "embedding_model"])

    op.create_table(
        "findings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _fk("repository_id", "repositories.id"),
        _fk("revision_id", "revisions.id"),
        _fk("file_id", "files.id", nullable=True),
        _fk("symbol_version_id", "symbol_versions.id", nullable=True),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("tool_name", sa.String(64), nullable=False),
        sa.Column("tool_version", sa.String(32), nullable=False),
        sa.Column("rule_id", sa.String(128), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("file_path", sa.String(2048), nullable=False),
        sa.Column("start_line", sa.Integer(), nullable=False),
        sa.Column("end_line", sa.Integer(), nullable=False),
        sa.Column("evidence", JSONType),
        sa.Column("confidence", sa.Float()),
        sa.Column("suggestion", sa.Text()),
        _ts(),
    )
    op.create_index("ix_findings_revision", "findings", ["revision_id"])
    op.create_index("ix_findings_revision_symbol", "findings", ["revision_id", "symbol_version_id"])

    op.create_table(
        "git_commits",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _fk("repository_id", "repositories.id"),
        sa.Column("commit_sha", sa.String(64), nullable=False),
        sa.Column("parent_shas", JSONType),
        sa.Column("author_name", sa.String(255)),
        sa.Column("author_email_hash", sa.String(64)),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("message_subject", sa.String(512), nullable=False),
        sa.Column("files_changed", sa.Integer(), nullable=False),
        sa.Column("insertions", sa.Integer(), nullable=False),
        sa.Column("deletions", sa.Integer(), nullable=False),
        _ts(),
        sa.UniqueConstraint("repository_id", "commit_sha", name="uq_git_commits_repository_id_commit_sha"),
    )
    op.create_index("ix_git_commits_repository_time", "git_commits", ["repository_id", "committed_at"])

    op.create_table(
        "git_file_changes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _fk("repository_id", "repositories.id"),
        _fk("commit_id", "git_commits.id"),
        sa.Column("path", sa.String(2048), nullable=False),
        sa.Column("old_path", sa.String(2048)),
        sa.Column("change_type", sa.String(16), nullable=False),
        sa.Column("insertions", sa.Integer(), nullable=False),
        sa.Column("deletions", sa.Integer(), nullable=False),
    )
    op.create_index("ix_git_file_changes_repo_path", "git_file_changes", ["repository_id", "path"])
    op.create_index("ix_git_file_changes_commit", "git_file_changes", ["commit_id"])


def downgrade() -> None:
    for table in ("git_file_changes", "git_commits", "findings", "embeddings", "code_chunks", "llm_requests"):
        op.drop_table(table)
