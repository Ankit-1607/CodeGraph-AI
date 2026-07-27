from __future__ import annotations

import uuid

from fastapi import APIRouter, Query
from pydantic import BaseModel

from apps.api.dependencies import SessionDep
from packages.git_intelligence import history_for_path, hotspots
from packages.graph.service import GraphService
from packages.llm.tools.git import DEFINITIONS, CommitOut, HotspotOut

router = APIRouter(tags=["git"])


class HotspotsResponse(BaseModel):
    repository_id: uuid.UUID
    revision_id: uuid.UUID
    since_days: int | None
    items: list[HotspotOut]
    definitions: dict[str, str]


class HistoryResponse(BaseModel):
    repository_id: uuid.UUID
    path: str
    commits: list[CommitOut]


@router.get("/repositories/{repository_id}/git-hotspots", response_model=HotspotsResponse)
def git_hotspots(
    repository_id: uuid.UUID,
    session: SessionDep,
    revision_id: uuid.UUID | None = None,
    since_days: int | None = Query(default=None, ge=1, le=3650),
    limit: int = Query(default=20, ge=1, le=100),
) -> HotspotsResponse:
    revision = GraphService(session).revision(repository_id, revision_id)
    items = hotspots(session, repository_id, revision_id=revision.id, since_days=since_days, limit=limit)
    return HotspotsResponse(
        repository_id=repository_id,
        revision_id=revision.id,
        since_days=since_days,
        items=[HotspotOut(**h.__dict__) for h in items],
        definitions=DEFINITIONS,
    )


@router.get("/repositories/{repository_id}/git-history", response_model=HistoryResponse)
def git_history(
    repository_id: uuid.UUID,
    session: SessionDep,
    path: str = Query(max_length=2048),
    limit: int = Query(default=50, ge=1, le=200),
) -> HistoryResponse:
    GraphService(session).revision(repository_id, None)
    commits = [
        CommitOut(
            commit_sha=c.commit_sha,
            committed_at=c.committed_at,
            author_name=c.author_name,
            subject=c.message_subject,
            change_type=ch.change_type,
            insertions=ch.insertions,
            deletions=ch.deletions,
        )
        for c, ch in history_for_path(session, repository_id, path, limit=limit)
    ]
    return HistoryResponse(repository_id=repository_id, path=path, commits=commits)
