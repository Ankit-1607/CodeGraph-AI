"""Structured output contracts. Every factual section must cite evidence ids."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from packages.llm.interfaces import TaskType

RESPONSE_SCHEMA_VERSION = "1"


class Confidence(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")

    heading: str = Field(max_length=120)
    content: str = Field(max_length=6000)
    evidence_ids: list[str] = Field(default_factory=list, max_length=50)
    kind: str = Field(default="FACT", description="FACT (grounded) or INTERPRETATION (model analysis)")


class ExplanationOutput(BaseModel):
    """Schema the model must return for explanation tasks."""

    model_config = ConfigDict(extra="forbid")

    task_type: TaskType
    summary: str = Field(max_length=2000)
    sections: list[Section] = Field(default_factory=list, max_length=12)
    limitations: list[str] = Field(default_factory=list, max_length=20)
    confidence: Confidence
    suggested_followups: list[str] = Field(default_factory=list, max_length=5)


class ProposedEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    before: str = Field(min_length=1, max_length=6000)
    after: str = Field(max_length=6000)


class InvestigationOutput(ExplanationOutput):
    edits: list[ProposedEdit] = Field(default_factory=list, max_length=3, exclude=True)
    _diff: str = PrivateAttr(default="")

    @property
    def diff(self) -> str:
        return self._diff


class ReviewSeverity(StrEnum):
    INFO = "INFO"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class ReviewFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(max_length=160)
    severity: ReviewSeverity
    file_path: str
    start_line: int
    end_line: int
    symbol: str | None = None
    evidence_ids: list[str] = Field(min_length=1, max_length=20)
    reasoning: str = Field(max_length=3000)
    suggestion: str | None = Field(default=None, max_length=2000)
    confidence: Confidence
    hypothesis: bool = Field(default=False, description="True when not provable from evidence alone")


class ReviewOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_type: TaskType = TaskType.CODE_REVIEW
    summary: str = Field(max_length=2000)
    findings: list[ReviewFinding] = Field(default_factory=list, max_length=25)
    limitations: list[str] = Field(default_factory=list, max_length=20)
    confidence: Confidence


def json_schema_for(model: type[BaseModel]) -> dict[str, Any]:
    """Strict JSON schema for provider structured output (all properties required, no extras)."""
    schema = model.model_json_schema()
    _make_strict(schema)
    for definition in schema.get("$defs", {}).values():
        _make_strict(definition)
    return schema


def _make_strict(node: dict[str, Any]) -> None:
    if node.get("type") == "object" and "properties" in node:
        node["additionalProperties"] = False
        node["required"] = list(node["properties"].keys())
        for prop in node["properties"].values():
            prop.pop("default", None)
