"""Hybrid retrieval: lexical + vector candidates fused with RRF, then graph expansion.

Results are always filtered to one revision before ranking.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from heapq import nsmallest

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from packages.core.config import Settings
from packages.core.enums import EdgeType
from packages.embeddings import build_embedding_provider, cosine, tokenize
from packages.graph.service import GraphService
from packages.storage.models.analysis import CodeChunkRow, EmbeddingRow
from packages.storage.models.core import FileRow, RevisionRow, SymbolVersionRow

RETRIEVAL_STRATEGY_VERSION = "hybrid-rrf-v2"
RRF_K = 60
_TEST_MARKERS = ("/test/", "/tests/", "Test.java", "Tests.java", "IT.java")


def _is_test_path(path: str) -> bool:
    return any(m in path for m in _TEST_MARKERS)


@dataclass
class RetrievalHit:
    symbol_version_id: uuid.UUID
    symbol_id: uuid.UUID
    qualified_name: str
    kind: str
    file_path: str
    start_line: int
    end_line: int
    score: float
    lexical_rank: int | None = None
    vector_rank: int | None = None
    lexical_score: float | None = None
    vector_score: float | None = None
    matched_terms: list[str] = field(default_factory=list)
    expanded_from: uuid.UUID | None = None
    expansion_relationship: str | None = None


@dataclass
class RetrievalResult:
    revision_id: uuid.UUID
    query: str
    strategy_version: str
    hits: list[RetrievalHit]
    expansions: list[RetrievalHit]
    lexical_candidates: int
    vector_candidates: int


class RetrievalService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.s = session
        self.settings = settings

    # -- lexical ---------------------------------------------------------------------------

    def lexical(
        self, revision: RevisionRow, query: str, *, limit: int = 30
    ) -> list[tuple[SymbolVersionRow, float, list[str]]]:
        terms = list(dict.fromkeys(tokenize(query)))
        if not terms:
            return []
        clauses = []
        for t in terms:
            pattern = f"%{t}%"
            clauses.append(SymbolVersionRow.qualified_name.ilike(pattern))
            clauses.append(CodeChunkRow.content.ilike(pattern))
        stmt = (
            select(SymbolVersionRow, CodeChunkRow.content, FileRow.path)
            .join(FileRow, FileRow.id == SymbolVersionRow.file_id)
            .outerjoin(CodeChunkRow, CodeChunkRow.symbol_version_id == SymbolVersionRow.id)
            .where(SymbolVersionRow.revision_id == revision.id, or_(*clauses))
            .execution_options(yield_per=128)
        )

        def scored() -> Iterator[tuple[SymbolVersionRow, float, list[str]]]:
            for sv, content, path in self.s.execute(stmt):
                name_tokens = set(tokenize(sv.name))
                body_tokens = set(tokenize(content or ""))
                matched = [t for t in terms if t in name_tokens or t in body_tokens]
                if not matched:
                    continue
                # Own-name matches weigh more than body matches; coverage of query terms dominates.
                score = sum(2.0 if t in name_tokens else 1.0 for t in matched) / (2.0 * len(terms))
                if sv.kind == "METHOD":
                    score += 0.05
                elif sv.kind in {"CONSTRUCTOR", "FIELD"}:
                    score -= 0.1
                if _is_test_path(path):
                    score -= 0.15
                yield sv, round(score, 4), matched

        return nsmallest(limit, scored(), key=lambda x: (-x[1], x[0].qualified_name, x[0].id))

    # -- vector ----------------------------------------------------------------------------

    def vector(self, revision: RevisionRow, query: str, *, limit: int = 30) -> list[tuple[uuid.UUID, float]]:
        if not self.settings.embeddings_enabled:
            return []
        provider = build_embedding_provider(self.settings)
        qvec = provider.embed([query])[0]
        rows = self.s.execute(
            select(CodeChunkRow.symbol_version_id, EmbeddingRow.vector, FileRow.path)
            .join(EmbeddingRow, EmbeddingRow.code_chunk_id == CodeChunkRow.id)
            .join(FileRow, FileRow.id == CodeChunkRow.file_id)
            .where(EmbeddingRow.revision_id == revision.id, EmbeddingRow.embedding_model == provider.model_name)
            .execution_options(yield_per=128)
        )
        # Exact cosine still scans the revision, but keeps only a batch and the top results in memory.
        scored = ((svid, cosine(qvec, vec) * (0.8 if _is_test_path(path) else 1.0)) for svid, vec, path in rows)
        best = nsmallest(limit, scored, key=lambda x: (-x[1], x[0]))
        return [(svid, round(s, 4)) for svid, s in best if s > 0]

    # -- fusion + expansion ----------------------------------------------------------------

    def search(self, revision: RevisionRow, query: str, *, limit: int = 10, expand: bool = True) -> RetrievalResult:
        lexical = self.lexical(revision, query, limit=max(limit * 3, 30))
        vector = self.vector(revision, query, limit=max(limit * 3, 30))
        fused: dict[uuid.UUID, RetrievalHit] = {}
        svs: dict[uuid.UUID, SymbolVersionRow] = {sv.id: sv for sv, _, _ in lexical}
        missing = [svid for svid, _ in vector if svid not in svs]
        if missing:
            for sv in self.s.scalars(select(SymbolVersionRow).where(SymbolVersionRow.id.in_(missing))).all():
                svs[sv.id] = sv
        paths = {}
        if svs:
            file_ids = {sv.file_id for sv in svs.values()}
            paths = dict(self.s.execute(select(FileRow.id, FileRow.path).where(FileRow.id.in_(file_ids))).all())

        def hit_for(sv: SymbolVersionRow) -> RetrievalHit:
            return fused.setdefault(
                sv.id,
                RetrievalHit(
                    symbol_version_id=sv.id,
                    symbol_id=sv.symbol_id,
                    qualified_name=sv.qualified_name,
                    kind=sv.kind,
                    file_path=paths.get(sv.file_id, ""),
                    start_line=sv.start_line,
                    end_line=sv.end_line,
                    score=0.0,
                ),
            )

        for rank, (sv, score, matched) in enumerate(lexical, start=1):
            h = hit_for(sv)
            h.lexical_rank, h.lexical_score, h.matched_terms = rank, score, matched
            h.score += 1.0 / (RRF_K + rank)
        for rank, (svid, score) in enumerate(vector, start=1):
            if svid not in svs:
                continue
            h = hit_for(svs[svid])
            h.vector_rank, h.vector_score = rank, score
            h.score += 1.0 / (RRF_K + rank)
        hits = sorted(fused.values(), key=lambda h: (-h.score, h.qualified_name))[:limit]
        for h in hits:
            h.score = round(h.score, 6)

        expansions: list[RetrievalHit] = []
        if expand and hits:
            graph = GraphService(self.s).graph(revision)
            seen = {h.symbol_version_id for h in hits}
            for h in hits[:3]:
                if not graph.has_node(h.symbol_version_id):
                    continue
                edges = graph.out_edges(h.symbol_version_id, frozenset({EdgeType.CALLS})) + graph.in_edges(
                    h.symbol_version_id, frozenset({EdgeType.CALLS})
                )
                for e in edges[:6]:
                    other = (
                        e.target_symbol_version_id
                        if e.source_symbol_version_id == h.symbol_version_id
                        else e.source_symbol_version_id
                    )
                    if other in seen:
                        continue
                    seen.add(other)
                    n = graph.node(other)
                    expansions.append(
                        RetrievalHit(
                            symbol_version_id=n.symbol_version_id,
                            symbol_id=n.symbol_id,
                            qualified_name=n.qualified_name,
                            kind=n.kind.value,
                            file_path=n.file_path,
                            start_line=n.start_line,
                            end_line=n.end_line,
                            score=0.0,
                            expanded_from=h.symbol_version_id,
                            expansion_relationship=(
                                "CALLS" if e.source_symbol_version_id == h.symbol_version_id else "CALLED_BY"
                            ),
                        )
                    )
        return RetrievalResult(
            revision_id=revision.id,
            query=query,
            strategy_version=RETRIEVAL_STRATEGY_VERSION,
            hits=hits,
            expansions=expansions,
            lexical_candidates=len(lexical),
            vector_candidates=len(vector),
        )
