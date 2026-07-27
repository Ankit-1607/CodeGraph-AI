"""Check structured model output and citations without treating them as verified facts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from packages.llm.interfaces import LLMInvalidOutputError, TaskType
from packages.llm.schemas.evidence import EvidencePacket
from packages.llm.schemas.responses import Confidence, ExplanationOutput, ReviewOutput


@dataclass
class ValidationReport:
    valid: bool
    warnings: list[str] = field(default_factory=list)
    dropped_evidence_ids: list[str] = field(default_factory=list)
    downgraded_sections: list[str] = field(default_factory=list)
    rejected_findings: list[str] = field(default_factory=list)


def parse_output(raw: dict[str, Any], model: type[BaseModel]) -> BaseModel:
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        raise LLMInvalidOutputError(
            f"model output failed schema validation: {first.get('loc')}: {first.get('msg')}"
        ) from exc


def validate_explanation(
    output: ExplanationOutput, packet: EvidencePacket, expected_task: TaskType
) -> tuple[ExplanationOutput, ValidationReport]:
    """Check citation references, not the truth of model-written statements."""
    report = ValidationReport(valid=True)
    valid_ids = packet.evidence_ids()
    if output.task_type != expected_task:
        report.warnings.append(f"task_type {output.task_type} corrected to {expected_task}")
        output.task_type = expected_task
    uncited_fact = False
    for section in output.sections:
        kept = [e for e in section.evidence_ids if e in valid_ids]
        dropped = [e for e in section.evidence_ids if e not in valid_ids]
        if dropped:
            report.dropped_evidence_ids.extend(dropped)
            report.warnings.append(f"section {section.heading!r} cited unknown evidence ids {dropped}")
        section.evidence_ids = kept
        if section.kind.upper() == "FACT":
            report.downgraded_sections.append(section.heading)
            if not kept:
                uncited_fact = True
                report.warnings.append(f"section {section.heading!r} had no valid evidence")
        section.kind = "INTERPRETATION"
    if report.downgraded_sections:
        report.warnings.append("Model-written claims were labeled as interpretations; citations do not verify claims.")
    if output.confidence != Confidence.INSUFFICIENT_EVIDENCE:
        if not packet.evidence:
            output.confidence = Confidence.INSUFFICIENT_EVIDENCE
        elif not any(s.evidence_ids for s in output.sections):
            output.confidence = Confidence.LOW
        elif output.confidence == Confidence.HIGH:
            output.confidence = Confidence.MEDIUM
    if packet.context_budget.truncated and "truncated" not in " ".join(output.limitations).lower():
        output.limitations.append(
            f"Evidence was truncated: {packet.context_budget.omitted_items} item(s) omitted by context budget."
        )
    report.valid = not report.dropped_evidence_ids and not uncited_fact
    return output, report


def validate_review(output: ReviewOutput, packet: EvidencePacket) -> tuple[ReviewOutput, ValidationReport]:
    """Every finding must cite real evidence and point inside a cited item's location."""
    report = ValidationReport(valid=True)
    by_id = packet.by_id()
    kept = []
    for f in output.findings:
        cited = [by_id[e] for e in f.evidence_ids if e in by_id]
        unknown = [e for e in f.evidence_ids if e not in by_id]
        if unknown:
            report.dropped_evidence_ids.extend(unknown)
        if not cited:
            report.rejected_findings.append(f.title)
            report.warnings.append(f"finding {f.title!r} rejected: no valid evidence")
            continue
        located = [
            c
            for c in cited
            if c.file_path == f.file_path
            and c.start_line is not None
            and c.end_line is not None
            and c.start_line <= f.start_line
            and f.end_line <= c.end_line
        ]
        if not located:
            # Location not provable: keep as explicit hypothesis anchored to the first cited item.
            anchor = next((c for c in cited if c.file_path), None)
            if anchor is None:
                report.rejected_findings.append(f.title)
                report.warnings.append(f"finding {f.title!r} rejected: location not supported by evidence")
                continue
            f.file_path, f.start_line, f.end_line = (
                anchor.file_path or f.file_path,
                anchor.start_line or f.start_line,
                anchor.end_line or f.end_line,
            )
            f.hypothesis = True
            report.warnings.append(f"finding {f.title!r} re-anchored to evidence location and marked hypothesis")
        f.evidence_ids = [e for e in f.evidence_ids if e in by_id]
        f.hypothesis = True
        if f.confidence == Confidence.HIGH:
            f.confidence = Confidence.MEDIUM
        kept.append(f)
    output.findings = kept
    if output.confidence != Confidence.INSUFFICIENT_EVIDENCE:
        if not kept:
            output.confidence = Confidence.INSUFFICIENT_EVIDENCE
        elif output.confidence == Confidence.HIGH:
            output.confidence = Confidence.MEDIUM
    report.valid = not report.rejected_findings and not report.dropped_evidence_ids
    return output, report
