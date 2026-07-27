"""Evidence packet contract: the only repository information the LLM ever sees."""

from __future__ import annotations

from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from packages.llm.interfaces import TaskType

EVIDENCE_SCHEMA_VERSION = "1"


class EvidenceType(StrEnum):
    SYMBOL = "SYMBOL"
    SOURCE_SNIPPET = "SOURCE_SNIPPET"
    DEPENDENCY_EDGE = "DEPENDENCY_EDGE"
    DEPENDENCY_PATH = "DEPENDENCY_PATH"
    UNRESOLVED_REFERENCE = "UNRESOLVED_REFERENCE"
    GRAPH_METRIC = "GRAPH_METRIC"
    CYCLE = "CYCLE"
    IMPACT_NODE = "IMPACT_NODE"
    STATIC_FINDING = "STATIC_FINDING"
    GIT_CHANGE = "GIT_CHANGE"
    RETRIEVAL_RESULT = "RETRIEVAL_RESULT"
    TEST_REFERENCE = "TEST_REFERENCE"


class EvidenceItem(BaseModel):
    evidence_id: str
    type: EvidenceType
    # Location (authoritative, from storage) — used to validate citations.
    file_path: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    symbol_version_id: UUID | None = None
    symbol: str | None = None  # qualified name
    # Type-specific payload (relationship, metric value, snippet content, ...).
    data: dict[str, Any] = Field(default_factory=dict)
    untrusted_content: bool = False  # True when `data` carries repository-authored text
    redacted: bool = False
    estimated_tokens: int = 0


class RepositoryScope(BaseModel):
    repository_id: UUID
    repository_name: str
    revision_id: UUID
    commit_sha: str | None = None
    analysis_run_id: UUID | None = None


class TargetSymbol(BaseModel):
    symbol_id: UUID
    symbol_version_id: UUID
    qualified_name: str
    kind: str
    file_path: str
    start_line: int
    end_line: int
    signature: str | None = None


class ContextBudget(BaseModel):
    selected_items: int = 0
    omitted_items: int = 0
    estimated_tokens: int = 0
    budget_tokens: int = 0
    truncated: bool = False


class EvidencePacket(BaseModel):
    packet_id: str
    schema_version: str = EVIDENCE_SCHEMA_VERSION
    task_type: TaskType
    repository: RepositoryScope
    target: TargetSymbol | None = None
    secondary_target: TargetSymbol | None = None
    question: str | None = None
    evidence: list[EvidenceItem] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    context_budget: ContextBudget = Field(default_factory=ContextBudget)
    retrieval_strategy_version: str = "deterministic-graph-v1"
    source_policy: str = "SOURCE_ALLOWED"

    def evidence_ids(self) -> set[str]:
        return {e.evidence_id for e in self.evidence}

    def by_id(self) -> dict[str, EvidenceItem]:
        return {e.evidence_id: e for e in self.evidence}

    def for_model(self) -> dict[str, Any]:
        """Serialization sent to the provider. Identical structure, no internal UUID noise removed
        on purpose: the model must cite `evidence_id`, never ids."""
        return self.model_dump(mode="json", exclude={"repository": {"analysis_run_id"}})
