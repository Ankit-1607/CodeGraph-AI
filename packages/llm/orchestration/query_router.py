"""Rule-based query classification. No LLM call is needed to route a question."""

from __future__ import annotations

import re
from dataclasses import dataclass

from packages.llm.interfaces import TaskType

_PATTERNS: list[tuple[TaskType, re.Pattern[str]]] = [
    (
        TaskType.CODE_REVIEW,
        re.compile(r"\b(review\w*|code smell\w*|bugs?|vulnerab\w*|risks? in|issues? (in|with))\b", re.I),
    ),
    (
        TaskType.IMPACT_EXPLANATION,
        re.compile(
            r"\b(impact\w*|affected|affects?|break\w*|if i (change|modify|remove|rename)|blast radius|ripple\w*)\b",
            re.I,
        ),
    ),
    (
        TaskType.ARCHITECTURE_EXPLANATION,
        re.compile(
            r"\b(architect\w*|overall structure|modules?|packages?|layers?|coupl\w*|cycl\w*|circular|bottleneck\w*|central|important class\w*|hotspot\w*)\b",
            re.I,
        ),
    ),
    (
        TaskType.GIT_EXPLANATION,
        re.compile(r"\b(history|commits?|churn|changed (most|recently)|who changed|recently)\b", re.I),
    ),
    (
        TaskType.DEPENDENCY_EXPLANATION,
        re.compile(
            r"\b(depend\w*|call(s|ed|ers|ees|ing)?|interact\w*|relationship\w*|path (from|between|to)|uses?|rely|relies)\b",
            re.I,
        ),
    ),
    (
        TaskType.SYMBOL_EXPLANATION,
        re.compile(
            r"\b(what does|explain (this|the)? ?(method|class|function|code)|walk me through|how does .* work|purpose of)\b",
            re.I,
        ),
    ),
    (
        TaskType.CODE_DISCOVERY,
        re.compile(
            r"\b(where (is|are|does)|find|which (component|class|module|file)|locate|responsible for|implemented)\b",
            re.I,
        ),
    ),
]


@dataclass(frozen=True)
class RoutingDecision:
    task_type: TaskType
    reason: str
    requires_target: bool


def classify(question: str, *, has_target: bool, has_secondary_target: bool = False) -> RoutingDecision:
    q = question.strip()
    if not q:
        return RoutingDecision(TaskType.UNSUPPORTED_OR_NEEDS_CLARIFICATION, "empty question", False)
    for task, pattern in _PATTERNS:
        if pattern.search(q):
            if task in {
                TaskType.DEPENDENCY_EXPLANATION,
                TaskType.SYMBOL_EXPLANATION,
                TaskType.IMPACT_EXPLANATION,
                TaskType.CODE_REVIEW,
            }:
                if not has_target:
                    # Try discovery first so the user can pick a symbol.
                    return RoutingDecision(
                        TaskType.CODE_DISCOVERY, f"matched {task.value} but no target symbol given", False
                    )
                return RoutingDecision(task, f"matched {task.value} keywords", True)
            if task is TaskType.CODE_DISCOVERY and has_target:
                return RoutingDecision(TaskType.SYMBOL_EXPLANATION, "discovery wording with explicit target", True)
            return RoutingDecision(task, f"matched {task.value} keywords", False)
    if has_target:
        return RoutingDecision(TaskType.SYMBOL_EXPLANATION, "default for a question about a known symbol", True)
    return RoutingDecision(TaskType.CODE_DISCOVERY, "default for an open-ended question", False)
