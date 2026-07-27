"""`search_code` tool: hybrid retrieval exposed to the orchestrator."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field

from packages.core.config import get_settings
from packages.llm.tools.registry import ToolContext, ToolRegistry, ToolSpec
from packages.retrieval.service import RetrievalService


class SearchCodeRequest(BaseModel):
    query: str = Field(min_length=1, max_length=512)
    limit: int = Field(default=10, ge=1, le=50)
    expand_graph: bool = True


class HitOut(BaseModel):
    symbol_version_id: uuid.UUID
    symbol_id: uuid.UUID
    qualified_name: str
    kind: str
    file_path: str
    start_line: int
    end_line: int
    score: float
    lexical_rank: int | None
    vector_rank: int | None
    matched_terms: list[str]
    expanded_from: uuid.UUID | None = None
    expansion_relationship: str | None = None


class SearchCodeResponse(BaseModel):
    strategy_version: str
    hits: list[HitOut]
    expansions: list[HitOut]
    lexical_candidates: int
    vector_candidates: int


def search_code(ctx: ToolContext, req: SearchCodeRequest) -> SearchCodeResponse:
    result = RetrievalService(ctx.session, get_settings()).search(
        ctx.revision, req.query, limit=req.limit, expand=req.expand_graph
    )
    return SearchCodeResponse(
        strategy_version=result.strategy_version,
        hits=[HitOut(**h.__dict__) for h in result.hits],
        expansions=[HitOut(**h.__dict__) for h in result.expansions],
        lexical_candidates=result.lexical_candidates,
        vector_candidates=result.vector_candidates,
    )


def register(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            "search_code",
            "Hybrid lexical+vector search over symbols and code chunks.",
            SearchCodeRequest,
            SearchCodeResponse,
            search_code,
        )
    )
