"""LLM-backed explanation endpoints. Deterministic endpoints never depend on these."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from apps.api.dependencies import SessionDep, SettingsDep
from packages.llm.interfaces import LLMDisabledError, LLMError
from packages.llm.orchestration.query_service import (
    Answer,
    EvidenceReference,
    ModelMetadata,
    QueryService,
)
from packages.llm.providers.factory import build_provider

router = APIRouter(tags=["explanations"])


class ExplanationRequest(BaseModel):
    revision_id: uuid.UUID | None = None
    question: str | None = Field(default=None, max_length=2000)
    include_evidence_packet: bool = False


class DependencyExplanationRequest(ExplanationRequest):
    secondary_symbol_id: uuid.UUID | None = Field(default=None, description="explain the interaction with this symbol")
    depth: int = Field(default=2, ge=1, le=4)
    include_callers: bool = True


class ImpactExplanationRequest(ExplanationRequest):
    depth: int = Field(default=3, ge=1, le=4)


class QuestionRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    revision_id: uuid.UUID | None = None
    target_symbol_id: uuid.UUID | None = None
    secondary_symbol_id: uuid.UUID | None = None
    include_evidence_packet: bool = False


class ValidationOut(BaseModel):
    valid: bool
    warnings: list[str]
    dropped_evidence_ids: list[str]
    downgraded_sections: list[str]
    rejected_findings: list[str]


class AnswerResponse(BaseModel):
    answer_id: uuid.UUID
    repository_id: uuid.UUID
    revision_id: uuid.UUID
    commit_sha: str | None
    task_type: str
    status: str
    routing: dict[str, Any] | None = None
    clarification: dict[str, Any] | None = None
    answer: dict[str, Any] | None
    evidence_references: list[EvidenceReference]
    evidence_packet: dict[str, Any] | None = None
    validation: ValidationOut
    model_metadata: ModelMetadata


def _to_response(a: Answer, include_packet: bool) -> AnswerResponse:
    return AnswerResponse(
        answer_id=a.answer_id,
        repository_id=a.packet.repository.repository_id,
        revision_id=a.packet.repository.revision_id,
        commit_sha=a.packet.repository.commit_sha,
        task_type=a.task_type.value,
        status=a.status,
        routing={"task_type": a.routing.task_type.value, "reason": a.routing.reason} if a.routing else None,
        clarification=a.clarification,
        answer=a.output.model_dump(mode="json") if a.output is not None else None,
        evidence_references=a.references,
        evidence_packet=a.packet.model_dump(mode="json") if include_packet else None,
        validation=ValidationOut(**a.validation.__dict__),
        model_metadata=a.model_metadata,
    )


def _service(session, settings) -> QueryService:  # noqa: ANN001
    return QueryService(session, settings, build_provider(settings))


def _llm_error(exc: LLMError) -> JSONResponse:
    code = status.HTTP_503_SERVICE_UNAVAILABLE if isinstance(exc, LLMDisabledError) else status.HTTP_502_BAD_GATEWAY
    body = {"error": {"code": exc.code, "message": str(exc)}}
    if isinstance(exc, LLMDisabledError):
        body["error"]["hint"] = "Deterministic endpoints (/dependencies, /impact, /architecture) remain available."
    return JSONResponse(status_code=code, content=body)


@router.post(
    "/repositories/{repository_id}/symbols/{symbol_id}/explanations/dependencies", response_model=AnswerResponse
)
async def explain_dependencies(
    repository_id: uuid.UUID,
    symbol_id: uuid.UUID,
    body: DependencyExplanationRequest,
    session: SessionDep,
    settings: SettingsDep,
):  # noqa: ANN201
    try:
        answer = await _service(session, settings).explain_dependencies(
            repository_id,
            symbol_id,
            revision_id=body.revision_id,
            secondary_symbol_id=body.secondary_symbol_id,
            depth=body.depth,
            include_callers=body.include_callers,
            question=body.question,
        )
    except LLMError as exc:
        return _llm_error(exc)
    return _to_response(answer, body.include_evidence_packet)


@router.post("/repositories/{repository_id}/symbols/{symbol_id}/explanations/symbol", response_model=AnswerResponse)
async def explain_symbol(
    repository_id: uuid.UUID, symbol_id: uuid.UUID, body: ExplanationRequest, session: SessionDep, settings: SettingsDep
):  # noqa: ANN201
    try:
        answer = await _service(session, settings).explain_symbol(
            repository_id, symbol_id, revision_id=body.revision_id, question=body.question
        )
    except LLMError as exc:
        return _llm_error(exc)
    return _to_response(answer, body.include_evidence_packet)


@router.post("/repositories/{repository_id}/symbols/{symbol_id}/explanations/impact", response_model=AnswerResponse)
async def explain_impact(
    repository_id: uuid.UUID,
    symbol_id: uuid.UUID,
    body: ImpactExplanationRequest,
    session: SessionDep,
    settings: SettingsDep,
):  # noqa: ANN201
    try:
        answer = await _service(session, settings).explain_impact(
            repository_id, symbol_id, revision_id=body.revision_id, depth=body.depth, question=body.question
        )
    except LLMError as exc:
        return _llm_error(exc)
    return _to_response(answer, body.include_evidence_packet)


@router.post("/repositories/{repository_id}/explanations/architecture", response_model=AnswerResponse)
async def explain_architecture(
    repository_id: uuid.UUID, body: ExplanationRequest, session: SessionDep, settings: SettingsDep
):  # noqa: ANN201
    try:
        answer = await _service(session, settings).explain_architecture(
            repository_id, revision_id=body.revision_id, question=body.question
        )
    except LLMError as exc:
        return _llm_error(exc)
    return _to_response(answer, body.include_evidence_packet)


@router.post("/repositories/{repository_id}/questions", response_model=AnswerResponse)
async def ask_question(
    repository_id: uuid.UUID, body: QuestionRequest, session: SessionDep, settings: SettingsDep, request: Request
):  # noqa: ANN201
    try:
        answer = await _service(session, settings).answer_question(
            repository_id,
            body.question,
            revision_id=body.revision_id,
            target_symbol_id=body.target_symbol_id,
            secondary_symbol_id=body.secondary_symbol_id,
        )
    except LLMError as exc:
        return _llm_error(exc)
    return _to_response(answer, body.include_evidence_packet)
