"""CODE_DISCOVERY: open-ended questions answered from hybrid retrieval evidence."""

from __future__ import annotations

import time
import uuid

from packages.llm.interfaces import TaskType
from packages.llm.orchestration.context_builder import EvidenceBuilder
from packages.llm.orchestration.query_service import Answer, QueryService, _Timed
from packages.llm.schemas.evidence import EvidenceType
from packages.llm.schemas.responses import ExplanationOutput
from packages.llm.tools.dependencies import SymbolRequest
from packages.llm.tools.search import SearchCodeRequest
from packages.llm.tools.symbols import ResolveSymbolRequest
from packages.retrieval.service import RETRIEVAL_STRATEGY_VERSION


async def discover(
    svc: QueryService, repository_id: uuid.UUID, question: str, *, revision_id: uuid.UUID | None
) -> Answer:
    timings: dict[str, int] = {}
    t0 = time.perf_counter()
    builder, ctx = svc._context(repository_id, revision_id)
    b = EvidenceBuilder(svc.settings)
    with _Timed(timings, "retrieval"):
        result = svc.registry.invoke(ctx, "search_code", SearchCodeRequest(query=question, limit=8, expand_graph=True))
    with _Timed(timings, "evidence"):
        for rank, hit in enumerate(result.hits, start=1):
            b.add(
                EvidenceType.RETRIEVAL_RESULT,
                dedupe_key=("hit", hit.symbol_version_id),
                prefix="hit",
                file_path=hit.file_path,
                start_line=hit.start_line,
                end_line=hit.end_line,
                symbol_version_id=hit.symbol_version_id,
                symbol=hit.qualified_name,
                data={
                    "summary": f"#{rank} {hit.qualified_name} ({hit.kind}) rrf={hit.score}",
                    "rank": rank,
                    "rrf_score": hit.score,
                    "lexical_rank": hit.lexical_rank,
                    "vector_rank": hit.vector_rank,
                    "matched_terms": hit.matched_terms,
                    "kind": hit.kind,
                },
            )
        for hit in result.hits[:3]:
            try:
                ref = svc.registry.invoke(
                    ctx, "resolve_symbol", ResolveSymbolRequest(symbol_id=hit.symbol_version_id)
                ).match
            except Exception:  # noqa: BLE001
                continue
            if ref is None:
                continue
            builder._add_source_for(b, ref, max_lines=40)
            if ref.kind in {"FUNCTION", "METHOD", "CONSTRUCTOR"}:
                callees = svc.registry.invoke(ctx, "get_callees", SymbolRequest(symbol_id=ref.symbol_version_id))
                for rel in callees.relationships[:5]:
                    b.add_edge(rel, depth=1)
        for exp in result.expansions[:8]:
            b.add(
                EvidenceType.RETRIEVAL_RESULT,
                dedupe_key=("hit", exp.symbol_version_id),
                prefix="exp",
                file_path=exp.file_path,
                start_line=exp.start_line,
                end_line=exp.end_line,
                symbol_version_id=exp.symbol_version_id,
                symbol=exp.qualified_name,
                data={
                    "summary": f"graph expansion: {exp.qualified_name} ({exp.expansion_relationship})",
                    "expansion": True,
                    "relationship": exp.expansion_relationship,
                },
            )
        if not result.hits:
            b.limitation("Lexical and vector retrieval returned no candidates for this question.")
        elif result.hits[0].score < 2.0 / (60 + 5):
            b.limitation("Retrieval confidence is low: top candidates were weak matches.")
        b.limitation(
            f"Retrieval strategy {RETRIEVAL_STRATEGY_VERSION}: {result.lexical_candidates} lexical and "
            f"{result.vector_candidates} vector candidates considered."
        )
    packet = builder._finish(b, TaskType.CODE_DISCOVERY, None, question=question)
    packet.retrieval_strategy_version = RETRIEVAL_STRATEGY_VERSION
    return await svc._run(packet, ctx, ExplanationOutput, timings, t0)
