from __future__ import annotations

import uuid

from fastapi import APIRouter, Query

from apps.api.dependencies import SessionDep
from apps.api.schemas import ArchitectureResponse, CycleOut
from packages.graph.service import GraphService

router = APIRouter(tags=["graph"])


@router.get("/repositories/{repository_id}/architecture", response_model=ArchitectureResponse)
def architecture(
    repository_id: uuid.UUID,
    session: SessionDep,
    revision_id: uuid.UUID | None = None,
    top: int = Query(default=50, ge=1, le=1000),
) -> ArchitectureResponse:
    svc = GraphService(session)
    revision = svc.revision(repository_id, revision_id)
    return ArchitectureResponse.from_metrics(repository_id, revision.id, svc.architecture(revision), top=top)


@router.get("/repositories/{repository_id}/coupling", response_model=ArchitectureResponse)
def coupling(
    repository_id: uuid.UUID, session: SessionDep, revision_id: uuid.UUID | None = None
) -> ArchitectureResponse:
    svc = GraphService(session)
    revision = svc.revision(repository_id, revision_id)
    resp = ArchitectureResponse.from_metrics(repository_id, revision.id, svc.architecture(revision))
    resp.types.sort(key=lambda t: -(t.fan_in + t.fan_out))
    return resp


@router.get("/repositories/{repository_id}/cycles", response_model=list[CycleOut])
def cycles(repository_id: uuid.UUID, session: SessionDep, revision_id: uuid.UUID | None = None) -> list[CycleOut]:
    svc = GraphService(session)
    revision = svc.revision(repository_id, revision_id)
    return [CycleOut(**c.__dict__) for c in svc.architecture(revision).cycles]
