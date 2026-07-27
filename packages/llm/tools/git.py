"""`get_git_history` tool."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from packages.git_intelligence import history_for_path, hotspots
from packages.llm.tools.registry import ToolContext, ToolRegistry, ToolSpec
from packages.storage.repositories.core import FileStore, SymbolStore


class GitHistoryRequest(BaseModel):
    symbol_id: uuid.UUID | None = None
    path: str | None = Field(default=None, max_length=2048)
    since_days: int | None = Field(default=None, ge=1, le=3650)
    limit: int = Field(default=20, ge=1, le=100)


class CommitOut(BaseModel):
    commit_sha: str
    committed_at: datetime
    author_name: str | None
    subject: str
    change_type: str
    insertions: int
    deletions: int


class HotspotOut(BaseModel):
    path: str
    change_count: int
    churn: int
    last_changed_at: datetime | None
    authors: int
    complexity_findings: int
    score: float


class GitHistoryResponse(BaseModel):
    path: str | None
    commits: list[CommitOut]
    hotspots: list[HotspotOut]
    since_days: int | None
    definitions: dict[str, str]


DEFINITIONS = {
    "change_count": "Number of commits touching the path within the window.",
    "churn": "Sum of inserted + deleted lines across those commits (git --numstat).",
    "score": (
        "change_count * (1 + complexity_findings in the analyzed revision). "
        "Heuristic for review attention, not defect proof."
    ),
}


def get_git_history(ctx: ToolContext, req: GitHistoryRequest) -> GitHistoryResponse:
    path = req.path
    if req.symbol_id is not None and path is None:
        sv = SymbolStore(ctx.session).resolve_in_revision(ctx.revision.id, req.symbol_id)
        file = FileStore(ctx.session).get(sv.file_id)
        path = file.path if file else None
    commits = []
    if path:
        for c, ch in history_for_path(ctx.session, ctx.repository_id, path, limit=req.limit):
            commits.append(
                CommitOut(
                    commit_sha=c.commit_sha,
                    committed_at=c.committed_at,
                    author_name=c.author_name,
                    subject=c.message_subject,
                    change_type=ch.change_type,
                    insertions=ch.insertions,
                    deletions=ch.deletions,
                )
            )
    spots = hotspots(
        ctx.session, ctx.repository_id, revision_id=ctx.revision.id, since_days=req.since_days, limit=req.limit
    )
    return GitHistoryResponse(
        path=path,
        commits=commits,
        hotspots=[HotspotOut(**h.__dict__) for h in spots],
        since_days=req.since_days,
        definitions=DEFINITIONS,
    )


def register(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            "get_git_history",
            "Commit history for a path/symbol and repository hotspots.",
            GitHistoryRequest,
            GitHistoryResponse,
            get_git_history,
        )
    )
