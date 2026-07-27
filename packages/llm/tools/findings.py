"""`get_static_findings` tool."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field
from sqlalchemy import select

from packages.llm.tools.registry import ToolContext, ToolRegistry, ToolSpec
from packages.storage.models.analysis import FindingRow


class FindingsRequest(BaseModel):
    symbol_id: uuid.UUID | None = Field(
        default=None, description="symbol or symbol-version id; omit for whole revision"
    )
    include_children: bool = True
    severities: list[str] | None = None
    limit: int = Field(default=50, ge=1, le=200)


class FindingOut(BaseModel):
    finding_id: uuid.UUID
    source: str
    tool_name: str
    tool_version: str
    rule_id: str
    severity: str
    title: str
    description: str
    file_path: str
    start_line: int
    end_line: int
    symbol_version_id: uuid.UUID | None
    evidence: dict | None
    suggestion: str | None
    confidence: float | None

    @classmethod
    def from_row(cls, r: FindingRow) -> FindingOut:
        return cls(
            finding_id=r.id,
            source=r.source,
            tool_name=r.tool_name,
            tool_version=r.tool_version,
            rule_id=r.rule_id,
            severity=r.severity,
            title=r.title,
            description=r.description,
            file_path=r.file_path,
            start_line=r.start_line,
            end_line=r.end_line,
            symbol_version_id=r.symbol_version_id,
            evidence=r.evidence,
            suggestion=r.suggestion,
            confidence=r.confidence,
        )


class FindingsResponse(BaseModel):
    findings: list[FindingOut]
    total: int


def list_findings(ctx: ToolContext, req: FindingsRequest) -> FindingsResponse:
    stmt = select(FindingRow).where(FindingRow.revision_id == ctx.revision.id)
    if req.symbol_id is not None:
        from packages.storage.repositories.core import SymbolStore

        store = SymbolStore(ctx.session)
        sv = store.resolve_in_revision(ctx.revision.id, req.symbol_id)
        ids = [sv.id]
        if req.include_children:
            ids += [c.id for c in store.children(sv.id)]
        stmt = stmt.where(FindingRow.symbol_version_id.in_(ids))
    if req.severities:
        stmt = stmt.where(FindingRow.severity.in_(req.severities))
    rows = ctx.session.scalars(stmt.order_by(FindingRow.file_path, FindingRow.start_line)).all()
    return FindingsResponse(findings=[FindingOut.from_row(r) for r in rows[: req.limit]], total=len(rows))


def register(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            "get_static_findings",
            "Deterministic analyzer findings for a symbol or revision.",
            FindingsRequest,
            FindingsResponse,
            list_findings,
        )
    )
