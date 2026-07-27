from __future__ import annotations

import uuid

from fastapi import APIRouter, Query
from pydantic import BaseModel

from apps.api.dependencies import SessionDep, SettingsDep
from apps.api.routes.reasoning import AnswerResponse, ExplanationRequest, _llm_error, _service, _to_response
from packages.graph.service import GraphService
from packages.llm.interfaces import LLMError
from packages.llm.tools.findings import FindingOut, FindingsRequest, list_findings
from packages.llm.tools.registry import ToolContext

router = APIRouter(tags=["findings"])


class FindingsPage(BaseModel):
    repository_id: uuid.UUID
    revision_id: uuid.UUID
    items: list[FindingOut]
    total: int
    note: str = (
        "Deterministic analyzer output (source CUSTOM_RULE/STATIC_ANALYZER). "
        "AI review observations are returned separately by /reviews."
    )


@router.get("/repositories/{repository_id}/findings", response_model=FindingsPage)
def get_findings(
    repository_id: uuid.UUID,
    session: SessionDep,
    revision_id: uuid.UUID | None = None,
    symbol_id: uuid.UUID | None = None,
    severity: list[str] | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
) -> FindingsPage:
    revision = GraphService(session).revision(repository_id, revision_id)
    ctx = ToolContext(session=session, repository_id=repository_id, revision=revision)
    res = list_findings(ctx, FindingsRequest(symbol_id=symbol_id, severities=severity, limit=limit))
    return FindingsPage(repository_id=repository_id, revision_id=revision.id, items=res.findings, total=res.total)


@router.post("/repositories/{repository_id}/symbols/{symbol_id}/reviews", response_model=AnswerResponse)
async def review_symbol(
    repository_id: uuid.UUID, symbol_id: uuid.UUID, body: ExplanationRequest, session: SessionDep, settings: SettingsDep
):  # noqa: ANN201
    try:
        answer = await _service(session, settings).review_symbol(
            repository_id, symbol_id, revision_id=body.revision_id, question=body.question
        )
    except LLMError as exc:
        return _llm_error(exc)
    return _to_response(answer, body.include_evidence_packet)
