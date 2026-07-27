"""Later-phase entry points (discovery, review, git). Each is implemented by its feature package;
until then the orchestrator returns an honest clarification instead of a fabricated answer."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from packages.llm.interfaces import TaskType
from packages.llm.orchestration.query_router import RoutingDecision

if TYPE_CHECKING:
    from packages.llm.orchestration.query_service import Answer, QueryService


def _unsupported(
    svc: QueryService, repository_id: uuid.UUID, revision_id: uuid.UUID | None, question: str | None, task: TaskType
) -> Answer:
    answer = svc._clarification(
        repository_id,
        revision_id,
        question or "",
        RoutingDecision(task, f"{task.value} is not available in this deployment", False),
    )
    answer.task_type = task
    answer.clarification = {"reason": f"{task.value} requires a feature that is not enabled/implemented."}
    return answer


async def discover(
    svc: QueryService, repository_id: uuid.UUID, question: str, *, revision_id: uuid.UUID | None
) -> Answer:
    try:
        from packages.retrieval.discovery import discover as impl
    except ImportError:
        return _unsupported(svc, repository_id, revision_id, question, TaskType.CODE_DISCOVERY)
    return await impl(svc, repository_id, question, revision_id=revision_id)


async def review_symbol(
    svc: QueryService,
    repository_id: uuid.UUID,
    symbol_id: uuid.UUID,
    *,
    revision_id: uuid.UUID | None,
    question: str | None,
) -> Answer:
    try:
        from packages.static_analysis.review import review_symbol as impl
    except ImportError:
        return _unsupported(svc, repository_id, revision_id, question, TaskType.CODE_REVIEW)
    return await impl(svc, repository_id, symbol_id, revision_id=revision_id, question=question)


async def explain_history(
    svc: QueryService,
    repository_id: uuid.UUID,
    symbol_id: uuid.UUID | None,
    *,
    revision_id: uuid.UUID | None,
    question: str | None,
) -> Answer:
    try:
        from packages.git_intelligence.explain import explain_history as impl
    except ImportError:
        return _unsupported(svc, repository_id, revision_id, question, TaskType.GIT_EXPLANATION)
    return await impl(svc, repository_id, symbol_id, revision_id=revision_id, question=question)
