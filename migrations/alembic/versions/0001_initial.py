"""initial CCIM schema

Revision ID: 0001_initial
Revises:
Create Date: 2026-11-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _ts() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False)


def upgrade() -> None:
    op.create_table(
        "repositories",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("remote_url", sa.String(1024)),
        sa.Column("default_branch", sa.String(255)),
        sa.Column("local_path", sa.String(2048)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("metadata", JSONType),
        _ts(),
    )
    op.create_table(
        "revisions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("repository_id", sa.Uuid(), sa.ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False),
        sa.Column("commit_sha", sa.String(64)),
        sa.Column("branch_name", sa.String(255)),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("analysis_run_id", sa.Uuid()),
        _ts(),
    )
    op.create_index("ix_revisions_repository_state", "revisions", ["repository_id", "state"])
    op.create_table(
        "analysis_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("repository_id", sa.Uuid(), sa.ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision_id", sa.Uuid(), sa.ForeignKey("revisions.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("stage", sa.String(32)),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(64)),
        sa.Column("error_message", sa.Text()),
        sa.Column("stats", JSONType),
        _ts(),
    )
    op.create_index("ix_analysis_runs_repository_status", "analysis_runs", ["repository_id", "status"])
    op.create_table(
        "files",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("repository_id", sa.Uuid(), sa.ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision_id", sa.Uuid(), sa.ForeignKey("revisions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("path", sa.String(2048), nullable=False),
        sa.Column("language", sa.String(32), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("line_count", sa.Integer(), nullable=False),
        sa.Column("parse_status", sa.String(16), nullable=False),
        sa.Column("package", sa.String(1024)),
        sa.Column("content", sa.Text()),
        sa.Column("diagnostics", JSONType),
        _ts(),
        sa.UniqueConstraint("revision_id", "path", name="uq_files_revision_id_path"),
    )
    op.create_index("ix_files_repository_revision", "files", ["repository_id", "revision_id"])
    op.create_table(
        "symbols",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("repository_id", sa.Uuid(), sa.ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False),
        sa.Column("language", sa.String(32), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("stable_key", sa.String(2048), nullable=False),
        _ts(),
        sa.UniqueConstraint("repository_id", "stable_key", name="uq_symbols_repository_id_stable_key"),
    )
    op.create_table(
        "symbol_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("symbol_id", sa.Uuid(), sa.ForeignKey("symbols.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision_id", sa.Uuid(), sa.ForeignKey("revisions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("file_id", sa.Uuid(), sa.ForeignKey("files.id", ondelete="CASCADE"), nullable=False),
        sa.Column("parent_symbol_version_id", sa.Uuid(), sa.ForeignKey("symbol_versions.id", ondelete="CASCADE")),
        sa.Column("name", sa.String(512), nullable=False),
        sa.Column("qualified_name", sa.String(2048), nullable=False),
        sa.Column("signature", sa.String(2048)),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("visibility", sa.String(32)),
        sa.Column("start_line", sa.Integer(), nullable=False),
        sa.Column("end_line", sa.Integer(), nullable=False),
        sa.Column("start_column", sa.Integer(), nullable=False),
        sa.Column("end_column", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(64)),
        sa.Column("source_text", sa.Text()),
        sa.Column("metadata", JSONType),
        _ts(),
        sa.UniqueConstraint("revision_id", "symbol_id", name="uq_symbol_versions_revision_id_symbol_id"),
    )
    op.create_index("ix_symbol_versions_revision_qualified", "symbol_versions", ["revision_id", "qualified_name"])
    op.create_index("ix_symbol_versions_revision_kind", "symbol_versions", ["revision_id", "kind"])
    op.create_index("ix_symbol_versions_revision_name", "symbol_versions", ["revision_id", "name"])
    op.create_index("ix_symbol_versions_file", "symbol_versions", ["file_id"])
    op.create_table(
        "symbol_references",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("revision_id", sa.Uuid(), sa.ForeignKey("revisions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("file_id", sa.Uuid(), sa.ForeignKey("files.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_symbol_version_id", sa.Uuid(), sa.ForeignKey("symbol_versions.id", ondelete="CASCADE")),
        sa.Column("target_symbol_version_id", sa.Uuid(), sa.ForeignKey("symbol_versions.id", ondelete="SET NULL")),
        sa.Column("reference_kind", sa.String(32), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("resolution_status", sa.String(32), nullable=False),
        sa.Column("confidence", sa.Float()),
        sa.Column("start_line", sa.Integer(), nullable=False),
        sa.Column("end_line", sa.Integer(), nullable=False),
        sa.Column("start_column", sa.Integer(), nullable=False),
        sa.Column("end_column", sa.Integer(), nullable=False),
        sa.Column("resolver_name", sa.String(64)),
        sa.Column("resolver_version", sa.String(32)),
        sa.Column("evidence", JSONType),
        _ts(),
    )
    op.create_index(
        "ix_symbol_references_revision_source", "symbol_references", ["revision_id", "source_symbol_version_id"]
    )
    op.create_index("ix_symbol_references_revision_status", "symbol_references", ["revision_id", "resolution_status"])
    op.create_table(
        "edges",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("revision_id", sa.Uuid(), sa.ForeignKey("revisions.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "source_symbol_version_id",
            sa.Uuid(),
            sa.ForeignKey("symbol_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "target_symbol_version_id",
            sa.Uuid(),
            sa.ForeignKey("symbol_versions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("edge_type", sa.String(32), nullable=False),
        sa.Column("resolution_status", sa.String(32), nullable=False),
        sa.Column("confidence", sa.Float()),
        sa.Column("reference_id", sa.Uuid(), sa.ForeignKey("symbol_references.id", ondelete="SET NULL")),
        sa.Column("metadata", JSONType),
        _ts(),
    )
    op.create_index("ix_edges_revision_source", "edges", ["revision_id", "source_symbol_version_id"])
    op.create_index("ix_edges_revision_target", "edges", ["revision_id", "target_symbol_version_id"])
    op.create_index("ix_edges_revision_type", "edges", ["revision_id", "edge_type"])


def downgrade() -> None:
    for table in (
        "edges",
        "symbol_references",
        "symbol_versions",
        "symbols",
        "files",
        "analysis_runs",
        "revisions",
        "repositories",
    ):
        op.drop_table(table)
