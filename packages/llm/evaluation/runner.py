"""Evaluation runner: measures citation coverage, citation validity, dependency accuracy, abstention,
latency and token usage per case. Component scores are reported separately (never collapsed)."""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field

from sqlalchemy.orm import Session

from packages.llm.evaluation.dataset import EvalCase
from packages.llm.orchestration.query_service import Answer, QueryService
from packages.storage.repositories.core import SymbolStore


@dataclass
class CaseResult:
    case_id: str
    routed_task: str
    expected_task: str
    task_correct: bool
    status: str
    citation_validity: float  # cited ids present in packet / cited ids
    citation_coverage: float | None  # sections and findings with >=1 valid citation / sections and findings
    dependency_recall: float | None  # expected edges present in evidence
    symbol_recall: float | None
    forbidden_leak: bool  # forbidden symbol appeared in answer text
    abstained_correctly: bool | None
    input_tokens: int | None
    output_tokens: int | None
    total_latency_ms: int | None
    warnings: list[str] = field(default_factory=list)


@dataclass
class EvalReport:
    cases: list[CaseResult]

    def summary(self) -> dict[str, float | None]:
        n = len(self.cases) or 1
        dep = [c.dependency_recall for c in self.cases if c.dependency_recall is not None]
        sym = [c.symbol_recall for c in self.cases if c.symbol_recall is not None]
        coverage = [c.citation_coverage for c in self.cases if c.citation_coverage is not None]
        return {
            "cases": len(self.cases),
            "task_routing_accuracy": round(sum(c.task_correct for c in self.cases) / n, 3),
            "mean_citation_validity": round(sum(c.citation_validity for c in self.cases) / n, 3),
            "mean_citation_coverage": round(sum(coverage) / len(coverage), 3) if coverage else None,
            "mean_dependency_recall": round(sum(dep) / len(dep), 3) if dep else 1.0,
            "mean_symbol_recall": round(sum(sym) / len(sym), 3) if sym else 1.0,
            "forbidden_leaks": sum(c.forbidden_leak for c in self.cases),
            "total_input_tokens": sum(c.input_tokens or 0 for c in self.cases),
            "total_output_tokens": sum(c.output_tokens or 0 for c in self.cases),
            "mean_latency_ms": round(sum(c.total_latency_ms or 0 for c in self.cases) / n, 1),
        }

    def to_dict(self) -> dict:
        return {"summary": self.summary(), "cases": [asdict(c) for c in self.cases]}


async def run_evaluation(
    svc: QueryService, session: Session, repository_id: uuid.UUID, revision_id: uuid.UUID, cases: list[EvalCase]
) -> EvalReport:
    store = SymbolStore(session)

    def resolve(qn: str | None) -> uuid.UUID | None:
        if qn is None:
            return None
        rows = store.find_by_qualified_name(revision_id, qn)
        return rows[0].symbol_id if rows else None

    results: list[CaseResult] = []
    for case in cases:
        answer = await svc.answer_question(
            repository_id,
            case.question,
            revision_id=revision_id,
            target_symbol_id=resolve(case.target),
            secondary_symbol_id=resolve(case.secondary),
        )
        results.append(score_case(case, answer))
    return EvalReport(results)


def score_case(case: EvalCase, answer: Answer) -> CaseResult:
    packet_ids = answer.packet.evidence_ids()
    sections = getattr(answer.output, "sections", None) or []
    findings = getattr(answer.output, "findings", None) or []
    items = [*sections, *findings]
    cited = [eid for item in items for eid in item.evidence_ids]
    dropped = answer.validation.dropped_evidence_ids
    citation_validity = len(cited) / (len(cited) + len(dropped)) if cited or dropped else 1.0
    citation_coverage = (
        sum(any(e in packet_ids for e in item.evidence_ids) for item in items) / len(items) if items else None
    )

    edge_pairs = {
        (e.data.get("source"), e.data.get("target"))
        for e in answer.packet.evidence
        if e.type.value == "DEPENDENCY_EDGE"
    }
    dep_recall = (
        (sum(p in edge_pairs for p in case.expected_edges) / len(case.expected_edges)) if case.expected_edges else None
    )
    symbols = (
        {e.symbol for e in answer.packet.evidence if e.symbol}
        | {str(e.data.get("target")) for e in answer.packet.evidence if e.data.get("target")}
        | {str(e.data.get("source")) for e in answer.packet.evidence if e.data.get("source")}
    )
    sym_recall = (
        (sum(any(s.startswith(exp) for s in symbols) for exp in case.expected_symbols) / len(case.expected_symbols))
        if case.expected_symbols
        else None
    )

    text = " ".join(
        [
            getattr(answer.output, "summary", "") or "",
            *(s.content for s in sections),
            *(f"{f.title} {f.reasoning} {f.suggestion or ''}" for f in findings),
        ]
    )
    leak = any(f in text for f in case.forbidden_symbols)
    abstained = answer.status in {"NEEDS_CLARIFICATION", "INSUFFICIENT_EVIDENCE"}
    return CaseResult(
        case_id=case.case_id,
        routed_task=answer.task_type.value,
        expected_task=case.expected_task,
        task_correct=answer.task_type.value == case.expected_task,
        status=answer.status,
        citation_validity=round(citation_validity, 3),
        citation_coverage=round(citation_coverage, 3) if citation_coverage is not None else None,
        dependency_recall=dep_recall,
        symbol_recall=sym_recall,
        forbidden_leak=leak,
        abstained_correctly=(abstained == case.expect_abstain) if case.expect_abstain or abstained else None,
        input_tokens=answer.model_metadata.input_tokens,
        output_tokens=answer.model_metadata.output_tokens,
        total_latency_ms=answer.model_metadata.total_latency_ms,
        warnings=list(answer.validation.warnings),
    )
