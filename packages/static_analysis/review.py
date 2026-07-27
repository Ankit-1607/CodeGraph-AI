"""CODE_REVIEW: deterministic findings + source + graph context + tests -> structured review."""

from __future__ import annotations

import time
import uuid

from sqlalchemy import select

from packages.core.config import SourcePolicy
from packages.llm.interfaces import TaskType
from packages.llm.orchestration.context_builder import EvidenceBuilder
from packages.llm.orchestration.query_service import Answer, QueryService, _Timed
from packages.llm.schemas.evidence import EvidenceType
from packages.llm.schemas.responses import ReviewOutput
from packages.llm.tools.dependencies import SymbolRequest
from packages.llm.tools.findings import FindingsRequest
from packages.storage.models.core import FileRow, SymbolVersionRow
from packages.storage.repositories.core import SymbolStore

_TEST_PATH_MARKERS = ("/test/", "/tests/", "Test.java", "Tests.java", "IT.java")


async def review_symbol(
    svc: QueryService,
    repository_id: uuid.UUID,
    symbol_id: uuid.UUID,
    *,
    revision_id: uuid.UUID | None,
    question: str | None,
) -> Answer:
    timings: dict[str, int] = {}
    t0 = time.perf_counter()
    builder, ctx = svc._context(repository_id, revision_id)
    b = EvidenceBuilder(svc.settings)
    with _Timed(timings, "evidence"):
        target = builder._resolve(symbol_id)
        b.add_symbol(target, role="review_target")
        builder._add_source_for(b, target, max_lines=svc.settings.llm_max_snippet_lines)

        findings = svc.registry.invoke(ctx, "get_static_findings", FindingsRequest(symbol_id=target.symbol_version_id))
        for f in findings.findings:
            contains_source = f.rule_id == "SYNTAX_ERROR"
            redacted = contains_source and svc.settings.llm_source_policy is not SourcePolicy.SOURCE_ALLOWED
            b.add(
                EvidenceType.STATIC_FINDING,
                dedupe_key=("finding", f.finding_id),
                prefix="finding",
                file_path=f.file_path,
                start_line=f.start_line,
                end_line=f.end_line,
                symbol_version_id=f.symbol_version_id,
                symbol=target.qualified_name,
                untrusted_content=contains_source and not redacted,
                redacted=redacted,
                data={
                    "summary": f"{f.rule_id} ({f.severity}): {f.title}",
                    "rule_id": f.rule_id,
                    "severity": f.severity,
                    "title": f.title,
                    "description": "[REDACTED BY POLICY]" if redacted else f.description,
                    "tool": f"{f.tool_name}@{f.tool_version}",
                    "source": f.source,
                    "evidence": f.evidence,
                    "suggestion": f.suggestion,
                },
            )
        if not findings.findings:
            b.limitation("No deterministic analyzer findings for the target; review observations are hypotheses.")

        store = SymbolStore(ctx.session)
        members = [target.symbol_version_id]
        if target.kind in {"CLASS", "INTERFACE", "ENUM"}:
            children = store.children(target.symbol_version_id)
            members += [c.id for c in children]
            for c in children[:6]:
                if c.kind in {"METHOD", "CONSTRUCTOR"}:
                    ref = builder._resolve(c.id)
                    builder._add_source_for(b, ref, max_lines=40)
        for member_id in members[:8]:
            callers = svc.registry.invoke(ctx, "get_callers", SymbolRequest(symbol_id=member_id))
            for rel in callers.relationships[:4]:
                b.add_edge(rel, depth=1)
            callees = svc.registry.invoke(ctx, "get_callees", SymbolRequest(symbol_id=member_id))
            for rel in callees.relationships[:6]:
                b.add_edge(rel, depth=1)

        for test in _related_tests(ctx.session, ctx.revision.id, target.qualified_name):
            b.add(
                EvidenceType.TEST_REFERENCE,
                dedupe_key=("test", test.id),
                prefix="test",
                file_path=test.file.path,
                start_line=test.start_line,
                end_line=test.end_line,
                symbol_version_id=test.id,
                symbol=test.qualified_name,
                data={"summary": f"related test {test.qualified_name}", "heuristic": "name/path match"},
            )
        builder._add_unresolved(b, target)
        b.limitation(
            "Findings come from codegraph-java-rules (custom AST rules); "
            "PMD/SpotBugs are not integrated in this deployment."
        )
    packet = builder._finish(b, TaskType.CODE_REVIEW, target, question=question)
    return await svc._run(packet, ctx, ReviewOutput, timings, t0)


def _related_tests(session, revision_id: uuid.UUID, qualified_name: str, limit: int = 5) -> list[SymbolVersionRow]:  # noqa: ANN001
    simple = qualified_name.split("(")[0].rsplit(".", 1)[-1]
    owner = qualified_name.split("(")[0].rsplit(".", 2)[-2] if qualified_name.count(".") >= 2 else simple
    rows = session.execute(
        select(SymbolVersionRow, FileRow)
        .join(FileRow, FileRow.id == SymbolVersionRow.file_id)
        .where(SymbolVersionRow.revision_id == revision_id, SymbolVersionRow.kind == "METHOD")
    ).all()
    related = []
    for sv, f in rows:
        if not any(m in f.path for m in _TEST_PATH_MARKERS):
            continue
        if simple.lower() in sv.name.lower() or owner.lower() in f.path.lower():
            sv.file = f
            related.append(sv)
    return related[:limit]
