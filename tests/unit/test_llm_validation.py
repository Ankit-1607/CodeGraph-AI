from __future__ import annotations

import uuid

import pytest

from packages.core.config import Settings
from packages.llm.interfaces import LLMInvalidOutputError, TaskType
from packages.llm.orchestration.context_builder import EvidenceBuilder
from packages.llm.orchestration.query_router import classify
from packages.llm.orchestration.response_validator import (
    parse_output,
    validate_explanation,
    validate_review,
)
from packages.llm.schemas.evidence import (
    ContextBudget,
    EvidenceItem,
    EvidencePacket,
    EvidenceType,
    RepositoryScope,
)
from packages.llm.schemas.responses import (
    Confidence,
    ExplanationOutput,
    ReviewOutput,
    json_schema_for,
)


def _packet(items: list[EvidenceItem], truncated: bool = False) -> EvidencePacket:
    return EvidencePacket(
        packet_id="p",
        task_type=TaskType.DEPENDENCY_EXPLANATION,
        repository=RepositoryScope(repository_id=uuid.uuid4(), repository_name="r", revision_id=uuid.uuid4()),
        evidence=items,
        context_budget=ContextBudget(
            selected_items=len(items), omitted_items=3 if truncated else 0, truncated=truncated
        ),
    )


def _item(eid: str, etype: EvidenceType = EvidenceType.DEPENDENCY_EDGE, **kw) -> EvidenceItem:  # noqa: ANN003
    return EvidenceItem(
        evidence_id=eid,
        type=etype,
        file_path=kw.get("file_path", "A.java"),
        start_line=kw.get("start", 10),
        end_line=kw.get("end", 20),
        data={},
    )


def test_strict_schema_forbids_extra_and_requires_all() -> None:
    schema = json_schema_for(ExplanationOutput)
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])
    section = schema["$defs"]["Section"]
    assert section["additionalProperties"] is False and "evidence_ids" in section["required"]


def test_parse_output_rejects_extra_keys_and_bad_enum() -> None:
    with pytest.raises(LLMInvalidOutputError):
        parse_output(
            {
                "task_type": "DEPENDENCY_EXPLANATION",
                "summary": "s",
                "sections": [],
                "limitations": [],
                "confidence": "MAYBE",
                "suggested_followups": [],
            },
            ExplanationOutput,
        )
    with pytest.raises(LLMInvalidOutputError):
        parse_output(
            {
                "task_type": "DEPENDENCY_EXPLANATION",
                "summary": "s",
                "sections": [],
                "limitations": [],
                "confidence": "HIGH",
                "suggested_followups": [],
                "extra": 1,
            },
            ExplanationOutput,
        )


def test_validate_explanation_drops_fabricated_citations_and_downgrades() -> None:
    packet = _packet([_item("ev-1"), _item("ev-2")], truncated=True)
    output = ExplanationOutput.model_validate(
        {
            "task_type": "SYMBOL_EXPLANATION",  # wrong task; corrected
            "summary": "s",
            "sections": [
                {"heading": "Direct", "content": "x", "evidence_ids": ["ev-1", "ev-999"], "kind": "FACT"},
                {"heading": "Invented", "content": "y", "evidence_ids": ["ev-404"], "kind": "FACT"},
                {"heading": "Opinion", "content": "z", "evidence_ids": [], "kind": "INTERPRETATION"},
            ],
            "limitations": [],
            "confidence": "HIGH",
            "suggested_followups": [],
        }
    )
    fixed, report = validate_explanation(output, packet, TaskType.DEPENDENCY_EXPLANATION)
    assert fixed.task_type is TaskType.DEPENDENCY_EXPLANATION
    assert fixed.sections[0].evidence_ids == ["ev-1"]
    assert fixed.sections[1].kind == "INTERPRETATION" and fixed.sections[1].evidence_ids == []
    assert set(report.dropped_evidence_ids) == {"ev-999", "ev-404"}
    assert report.downgraded_sections == ["Direct", "Invented"]
    assert report.valid is False
    assert any("truncated" in lim.lower() for lim in fixed.limitations)


def test_validate_explanation_lowers_confidence_without_facts() -> None:
    packet = _packet([_item("ev-1")])
    output = ExplanationOutput(
        task_type=TaskType.DEPENDENCY_EXPLANATION,
        summary="s",
        confidence=Confidence.HIGH,
        sections=[{"heading": "h", "content": "c", "evidence_ids": ["nope"], "kind": "FACT"}],
    )  # type: ignore[list-item]
    fixed, _ = validate_explanation(output, packet, TaskType.DEPENDENCY_EXPLANATION)
    assert fixed.confidence is Confidence.LOW
    empty_packet = _packet([])
    output = ExplanationOutput(
        task_type=TaskType.DEPENDENCY_EXPLANATION, summary="s", confidence=Confidence.HIGH, sections=[]
    )
    fixed, _ = validate_explanation(output, empty_packet, TaskType.DEPENDENCY_EXPLANATION)
    assert fixed.confidence is Confidence.INSUFFICIENT_EVIDENCE


def test_valid_citation_cannot_turn_model_text_into_fact() -> None:
    packet = _packet([_item("ev-1")])
    output = ExplanationOutput.model_validate(
        {
            "task_type": TaskType.DEPENDENCY_EXPLANATION,
            "summary": "Unrelated claim",
            "confidence": "HIGH",
            "sections": [{"heading": "h", "content": "Unrelated", "evidence_ids": ["ev-1"], "kind": "FACT"}],
        }
    )
    fixed, report = validate_explanation(output, packet, TaskType.DEPENDENCY_EXPLANATION)
    assert report.valid and fixed.sections[0].evidence_ids == ["ev-1"]
    assert fixed.sections[0].kind == "INTERPRETATION" and fixed.confidence == Confidence.MEDIUM


def test_validate_review_rejects_unsupported_and_reanchors() -> None:
    snippet = _item("src-1", EvidenceType.SOURCE_SNIPPET, file_path="P.java", start=40, end=60)
    finding_ev = _item("sf-1", EvidenceType.STATIC_FINDING, file_path="P.java", start=45, end=50)
    packet = _packet([snippet, finding_ev])
    output = ReviewOutput.model_validate(
        {
            "task_type": "CODE_REVIEW",
            "summary": "s",
            "confidence": "HIGH",
            "limitations": [],
            "findings": [
                {
                    "title": "ok",
                    "severity": "HIGH",
                    "file_path": "P.java",
                    "start_line": 45,
                    "end_line": 50,
                    "symbol": None,
                    "evidence_ids": ["sf-1"],
                    "reasoning": "r",
                    "suggestion": None,
                    "confidence": "HIGH",
                    "hypothesis": False,
                },
                {
                    "title": "wrong-file",
                    "severity": "LOW",
                    "file_path": "Q.java",
                    "start_line": 1,
                    "end_line": 2,
                    "symbol": None,
                    "evidence_ids": ["src-1"],
                    "reasoning": "r",
                    "suggestion": None,
                    "confidence": "HIGH",
                    "hypothesis": False,
                },
                {
                    "title": "fabricated",
                    "severity": "CRITICAL",
                    "file_path": "P.java",
                    "start_line": 1,
                    "end_line": 2,
                    "symbol": None,
                    "evidence_ids": ["ev-nope"],
                    "reasoning": "r",
                    "suggestion": None,
                    "confidence": "HIGH",
                    "hypothesis": False,
                },
                {
                    "title": "snippet-only",
                    "severity": "MEDIUM",
                    "file_path": "P.java",
                    "start_line": 41,
                    "end_line": 42,
                    "symbol": None,
                    "evidence_ids": ["src-1"],
                    "reasoning": "r",
                    "suggestion": None,
                    "confidence": "HIGH",
                    "hypothesis": False,
                },
            ],
        }
    )
    fixed, report = validate_review(output, packet)
    titles = [f.title for f in fixed.findings]
    assert titles == ["ok", "wrong-file", "snippet-only"]
    assert report.rejected_findings == ["fabricated"]
    reanchored = fixed.findings[1]
    assert reanchored.hypothesis is True and reanchored.file_path == "P.java" and reanchored.start_line == 40
    assert fixed.findings[2].confidence is Confidence.MEDIUM  # HIGH without analyzer evidence lowered
    assert fixed.findings[0].hypothesis and fixed.findings[0].confidence is Confidence.MEDIUM


def test_router_classification() -> None:
    assert (
        classify("Explain the dependencies of OrderService", has_target=True).task_type
        is TaskType.DEPENDENCY_EXPLANATION
    )
    assert (
        classify("How does OrderService interact with PaymentService?", has_target=True).task_type
        is TaskType.DEPENDENCY_EXPLANATION
    )
    assert (
        classify("What could be affected if I change UserService?", has_target=True).task_type
        is TaskType.IMPACT_EXPLANATION
    )
    assert classify("Explain the overall architecture", has_target=False).task_type is TaskType.ARCHITECTURE_EXPLANATION
    assert (
        classify("Which modules are tightly coupled?", has_target=False).task_type is TaskType.ARCHITECTURE_EXPLANATION
    )
    assert (
        classify("Where is payment authorization implemented?", has_target=False).task_type is TaskType.CODE_DISCOVERY
    )
    assert classify("What does this method do?", has_target=True).task_type is TaskType.SYMBOL_EXPLANATION
    assert classify("Review processPayment", has_target=True).task_type is TaskType.CODE_REVIEW
    # Target-requiring intent without a target falls back to discovery, never guesses a symbol.
    assert classify("Who calls processOrder?", has_target=False).task_type is TaskType.CODE_DISCOVERY
    assert classify("   ", has_target=False).task_type is TaskType.UNSUPPORTED_OR_NEEDS_CLARIFICATION


def test_evidence_builder_enforces_budget_and_dedupes() -> None:
    settings = Settings(_env_file=None, llm_max_evidence_items=2, llm_context_budget_tokens=100_000)
    b = EvidenceBuilder(settings)
    assert b.add(EvidenceType.SYMBOL, dedupe_key=("a",), prefix="s", data={"x": 1}) is not None
    assert b.add(EvidenceType.SYMBOL, dedupe_key=("a",), prefix="s", data={"x": 1}) is None  # duplicate
    assert b.add(EvidenceType.SYMBOL, dedupe_key=("b",), prefix="s", data={"x": 2}) is not None
    assert b.add(EvidenceType.SYMBOL, dedupe_key=("c",), prefix="s", data={"x": 3}) is None  # over item budget
    budget = b.budget()
    assert budget.selected_items == 2 and budget.omitted_items == 1 and budget.truncated is True
    assert [i.evidence_id for i in b.items] == ["ev-s-1", "ev-s-2"]
