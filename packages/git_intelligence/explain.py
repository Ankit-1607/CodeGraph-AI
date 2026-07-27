"""GIT_EXPLANATION: narrate change history and hotspots from indexed Git facts."""

from __future__ import annotations

import time
import uuid

from packages.core.config import SourcePolicy
from packages.llm.interfaces import TaskType
from packages.llm.orchestration.context_builder import EvidenceBuilder
from packages.llm.orchestration.query_service import Answer, QueryService, _Timed
from packages.llm.schemas.evidence import EvidenceType
from packages.llm.schemas.responses import ExplanationOutput
from packages.llm.tools.git import GitHistoryRequest


async def explain_history(
    svc: QueryService,
    repository_id: uuid.UUID,
    symbol_id: uuid.UUID | None,
    *,
    revision_id: uuid.UUID | None,
    question: str | None,
) -> Answer:
    timings: dict[str, int] = {}
    t0 = time.perf_counter()
    builder, ctx = svc._context(repository_id, revision_id)
    b = EvidenceBuilder(svc.settings)
    target = None
    with _Timed(timings, "evidence"):
        if symbol_id is not None:
            target = builder._resolve(symbol_id)
            b.add_symbol(target, role="target")
        history = svc.registry.invoke(ctx, "get_git_history", GitHistoryRequest(symbol_id=symbol_id, limit=15))
        allow_source = svc.settings.llm_source_policy is SourcePolicy.SOURCE_ALLOWED
        for c in history.commits:
            subject = c.subject if allow_source else "[REDACTED BY POLICY]"
            b.add(
                EvidenceType.GIT_CHANGE,
                dedupe_key=("commit", c.commit_sha, history.path),
                prefix="commit",
                file_path=history.path,
                data={
                    "summary": (
                        f"{c.commit_sha[:10]} {c.committed_at.date()} {c.change_type} "
                        f"+{c.insertions}/-{c.deletions}: {subject}"
                    ),
                    "commit_sha": c.commit_sha,
                    "committed_at": c.committed_at.isoformat(),
                    "change_type": c.change_type,
                    "insertions": c.insertions,
                    "deletions": c.deletions,
                    "subject": subject,
                },
                untrusted_content=allow_source,
                redacted=not allow_source,
            )
        for h in history.hotspots[:10]:
            b.add(
                EvidenceType.GIT_CHANGE,
                dedupe_key=("hotspot", h.path),
                prefix="hotspot",
                file_path=h.path,
                data={
                    "summary": (
                        f"hotspot {h.path}: changes={h.change_count} churn={h.churn} authors={h.authors} "
                        f"complexity_findings={h.complexity_findings} score={h.score}"
                    ),
                    "change_count": h.change_count,
                    "churn": h.churn,
                    "authors": h.authors,
                    "complexity_findings": h.complexity_findings,
                    "score": h.score,
                    "definitions": history.definitions,
                },
            )
        if not history.commits and not history.hotspots:
            b.limitation(
                "No Git history is indexed for this repository "
                "(not a Git checkout, shallow clone, or history indexing disabled)."
            )
        b.limitation(
            "Change frequency and churn describe activity, not quality; renames are tracked only when Git reports them."
        )
    packet = builder._finish(b, TaskType.GIT_EXPLANATION, target, question=question)
    return await svc._run(packet, ctx, ExplanationOutput, timings, t0)
