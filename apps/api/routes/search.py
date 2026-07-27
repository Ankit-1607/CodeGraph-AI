from __future__ import annotations

import uuid

from fastapi import APIRouter
from pydantic import BaseModel, Field

from apps.api.dependencies import SessionDep, SettingsDep
from packages.graph.service import GraphService
from packages.llm.tools.search import HitOut
from packages.retrieval.service import RetrievalService

router = APIRouter(tags=["search"])


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=512)
    revision_id: uuid.UUID | None = None
    limit: int = Field(default=10, ge=1, le=50)
    expand_graph: bool = True


class SearchResponse(BaseModel):
    repository_id: uuid.UUID
    revision_id: uuid.UUID
    query: str
    strategy_version: str
    hits: list[HitOut]
    expansions: list[HitOut]
    lexical_candidates: int
    vector_candidates: int


@router.post("/repositories/{repository_id}/search", response_model=SearchResponse)
def search(repository_id: uuid.UUID, body: SearchRequest, session: SessionDep, settings: SettingsDep) -> SearchResponse:
    revision = GraphService(session).revision(repository_id, body.revision_id)
    result = RetrievalService(session, settings).search(
        revision, body.query, limit=body.limit, expand=body.expand_graph
    )
    return SearchResponse(
        repository_id=repository_id,
        revision_id=revision.id,
        query=body.query,
        strategy_version=result.strategy_version,
        hits=[HitOut(**h.__dict__) for h in result.hits],
        expansions=[HitOut(**h.__dict__) for h in result.expansions],
        lexical_candidates=result.lexical_candidates,
        vector_candidates=result.vector_candidates,
    )
