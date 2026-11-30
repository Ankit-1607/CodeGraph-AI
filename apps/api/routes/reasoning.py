"""LLM-backed explanation endpoints. Deterministic endpoints never depend on these."""

from __future__ import annotations

import uuid
from io import BytesIO
from ipaddress import ip_address
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from apps.api.dependencies import SessionDep, SettingsDep
from packages.core.config import AppEnv, SourcePolicy
from packages.ingestion.patches import apply_reviewed_diff
from packages.llm.interfaces import LLMDisabledError, LLMError
from packages.llm.orchestration.investigation import investigate
from packages.llm.orchestration.query_service import (
    Answer,
    EvidenceReference,
    ModelMetadata,
    QueryService,
)
from packages.llm.providers.factory import build_provider
from packages.llm.schemas.responses import InvestigationOutput

router = APIRouter(tags=["explanations"])
MAX_PDF_BYTES = 2 * 1024 * 1024
MAX_PDF_PAGES = 10
MAX_PDF_TEXT = 6000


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


class DiffRevision(BaseModel):
    instruction: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    draft: str = Field(min_length=1, max_length=40000)


class ApplyInvestigationDiff(BaseModel):
    revision_id: uuid.UUID
    diff: str = Field(min_length=1, max_length=40000)
    approved: Literal[True]


class InvestigationRequest(BaseModel):
    kind: Literal["bug", "feature"]
    revision_id: uuid.UUID
    target_symbol_id: uuid.UUID | None = None
    search_terms: Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)] = ""
    expected: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    actual: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    reproduction: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    pdf_text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_PDF_TEXT)] = ""
    share_report: Literal[True]
    diff_revision: DiffRevision | None = None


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


class InvestigationResponse(AnswerResponse):
    proposed_diff: str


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


def _extract_pdf(data: bytearray) -> dict[str, str | bool]:
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise HTTPException(422, "Password-protected PDFs are not supported.")
        text = ""
        truncated = False
        for index, page in enumerate(reader.pages):
            if index >= MAX_PDF_PAGES or len(text) > MAX_PDF_TEXT:
                truncated = True
                break
            text += (page.extract_text() or "").strip() + "\n\n"
    except (PyPdfError, ValueError, RecursionError, OverflowError):
        raise HTTPException(422, "Could not read this PDF. Try a text-based PDF or paste the report.") from None
    if not text.strip():
        raise HTTPException(422, "No selectable text was found. Paste the report instead (OCR is not supported).")
    return {"text": text[:MAX_PDF_TEXT].strip(), "truncated": truncated or len(text.strip()) > MAX_PDF_TEXT}


@router.post("/investigation-pdf")
async def import_investigation_pdf(request: Request) -> dict[str, str | bool]:
    if request.headers.get("content-type") != "application/pdf":
        raise HTTPException(415, "Upload a PDF document.")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_PDF_BYTES:
            raise HTTPException(413, "Use a PDF no larger than 2 MiB.")
        data.extend(chunk)
    if not data.startswith(b"%PDF-"):
        raise HTTPException(422, "This file does not have a valid PDF header.")
    return await run_in_threadpool(_extract_pdf, data)


@router.post("/repositories/{repository_id}/investigations", response_model=InvestigationResponse)
async def run_investigation(
    repository_id: uuid.UUID, body: InvestigationRequest, session: SessionDep, settings: SettingsDep,
) -> JSONResponse | InvestigationResponse:
    details = {
        "Expected behavior": body.expected, "Actual behavior": body.actual,
        "Reproduction or evidence": body.reproduction, "PDF text": body.pdf_text,
    }
    if body.diff_revision:
        if settings.llm_source_policy is not SourcePolicy.SOURCE_ALLOWED:
            raise HTTPException(400, "Revising a code diff requires the server's SOURCE_ALLOWED policy.")
        details["User's follow-up change request"] = body.diff_revision.instruction
        details["Current draft diff (untrusted, not applied)"] = body.diff_revision.draft
    try:
        answer = await investigate(
            _service(session, settings), repository_id, body.revision_id, kind=body.kind,
            details=details,
            query=body.search_terms, target_symbol_id=body.target_symbol_id,
        )
    except LLMError as exc:
        return _llm_error(exc)
    answer.packet.question = None
    response = _to_response(answer, include_packet=True)
    diff = answer.output.diff if isinstance(answer.output, InvestigationOutput) else ""
    return InvestigationResponse(**response.model_dump(), proposed_diff=diff)


def _loopback(value: str | None) -> bool:
    try:
        return value is not None and ip_address(value).is_loopback
    except ValueError:
        return False


@router.post("/repositories/{repository_id}/patches/apply")
def apply_investigation_diff(
    repository_id: uuid.UUID, body: ApplyInvestigationDiff, request: Request,
    session: SessionDep, settings: SettingsDep,
) -> dict[str, list[str]]:
    if (
        not settings.allow_local_patch_apply or not settings.allow_local_repository_paths
        or settings.app_env is not AppEnv.DEVELOPMENT
    ):
        raise HTTPException(403, "Patch application is disabled. Enable ALLOW_LOCAL_PATCH_APPLY on a local dev server.")
    if (
        not request.client or not _loopback(request.client.host)
        or not (_loopback(request.url.hostname) or request.url.hostname == "localhost")
        or request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}"
    ):
        raise HTTPException(403, "Apply the reviewed patch from the local CodeGraph browser tab.")
    return {"changed_files": apply_reviewed_diff(session, settings, repository_id, body.revision_id, body.diff)}
