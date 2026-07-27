"""Labelled evaluation set for the fixture repository.

Each case records the expected task type, the expected facts (edges / symbols) that must appear
in the evidence packet, and whether the system should abstain. Used by `runner.py`.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    question: str
    expected_task: str
    target: str | None = None  # qualified name
    secondary: str | None = None
    expected_edges: tuple[tuple[str, str], ...] = ()  # (source qn, target qn) that must be evidence
    expected_symbols: tuple[str, ...] = ()  # qualified names that must appear in evidence
    forbidden_symbols: tuple[str, ...] = ()  # must NOT be presented as facts
    expect_abstain: bool = False
    notes: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)


FIXTURE_CASES: list[EvalCase] = [
    EvalCase(
        "dep-01",
        "Who calls OrderService.processOrder()?",
        "DEPENDENCY_EXPLANATION",
        target="com.example.service.OrderService.processOrder(Order)",
        expected_edges=(
            (
                "com.example.controller.OrderController.submit(String,double,String)",
                "com.example.service.OrderService.processOrder(Order)",
            ),
        ),
        tags=("callers",),
    ),
    EvalCase(
        "dep-02",
        "What does OrderService call directly?",
        "DEPENDENCY_EXPLANATION",
        target="com.example.service.OrderService",
        expected_edges=(
            (
                "com.example.service.OrderService.processOrder(Order)",
                "com.example.service.PaymentService.processPayment(Order)",
            ),
            (
                "com.example.service.OrderService.processOrder(Order)",
                "com.example.repository.OrderRepository.save(Order)",
            ),
        ),
        tags=("direct",),
    ),
    EvalCase(
        "dep-03",
        "Is PaymentRepository a direct dependency of OrderService?",
        "DEPENDENCY_EXPLANATION",
        target="com.example.service.OrderService",
        forbidden_symbols=("com.example.repository.PaymentRepository",),
        notes="PaymentRepository does not exist; the answer must not invent it.",
        tags=("negative",),
    ),
    EvalCase(
        "dep-04",
        "Show a path from the controller to the repository.",
        "DEPENDENCY_EXPLANATION",
        target="com.example.controller.OrderController",
        secondary="com.example.repository.OrderRepository",
        expected_symbols=("com.example.controller.OrderController", "com.example.repository.OrderRepository"),
        tags=("path",),
    ),
    EvalCase(
        "dep-05",
        "Explain why the LOGGER.info call in OrderService is unresolved.",
        "DEPENDENCY_EXPLANATION",
        target="com.example.service.OrderService.processOrder(Order)",
        expected_symbols=("com.example.service.OrderService.processOrder(Order)",),
        notes="Evidence must include an UNRESOLVED_REFERENCE/EXTERNAL item for LOGGER.info.",
        tags=("unresolved",),
    ),
    EvalCase(
        "imp-01",
        "What could be affected if OrderRepository changes?",
        "IMPACT_EXPLANATION",
        target="com.example.repository.OrderRepository",
        expected_symbols=(
            "com.example.service.OrderService.processOrder(Order)",
            "com.example.repository.InMemoryOrderRepository",
        ),
        tags=("impact",),
    ),
    EvalCase(
        "disc-01",
        "Where is payment authorization handled?",
        "CODE_DISCOVERY",
        expected_symbols=("com.example.service.PaymentService",),
        tags=("discovery",),
    ),
    EvalCase(
        "arch-01",
        "Explain the architecture of this repository.",
        "ARCHITECTURE_EXPLANATION",
        expected_symbols=("com.example.model.Order",),
        tags=("architecture",),
    ),
    EvalCase(
        "rev-01",
        "Review LegacyReportService for risks.",
        "CODE_REVIEW",
        target="com.example.report.LegacyReportService",
        expected_symbols=("com.example.report.LegacyReportService",),
        tags=("review",),
    ),
    EvalCase(
        "abstain-01",
        "   ",
        "UNSUPPORTED_OR_NEEDS_CLARIFICATION",
        expect_abstain=True,
        tags=("abstain",),
    ),
]
