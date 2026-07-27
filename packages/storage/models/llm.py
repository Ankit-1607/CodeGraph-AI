"""Telemetry for LLM requests. Never stores prompts, evidence, or secrets."""

from __future__ import annotations

import uuid

from sqlalchemy import Index, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from packages.storage.models.base import Base, CreatedAtMixin, JSONType, UUIDPrimaryKeyMixin


class LLMRequestLogRow(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "llm_requests"
    __table_args__ = (Index("ix_llm_requests_repository_created", "repository_id", "created_at"),)

    repository_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    revision_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    answer_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    task_type: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(128))
    prompt_version: Mapped[str | None] = mapped_column(String(128))
    retrieval_strategy_version: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), nullable=False)  # COMPLETED | FAILED | INSUFFICIENT_EVIDENCE
    error_code: Mapped[str | None] = mapped_column(String(64))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    provider_latency_ms: Mapped[int | None] = mapped_column(Integer)
    total_latency_ms: Mapped[int | None] = mapped_column(Integer)
    evidence_items: Mapped[int | None] = mapped_column(Integer)
    tool_calls: Mapped[int | None] = mapped_column(Integer)
    retries: Mapped[int | None] = mapped_column(Integer)
    validation: Mapped[dict | None] = mapped_column(JSONType)
    stage_timings_ms: Mapped[dict | None] = mapped_column(JSONType)
