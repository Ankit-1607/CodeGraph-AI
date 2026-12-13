"""Evidence packet construction: bounded, deduplicated, revision-scoped, policy-aware."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from packages.core.config import Settings, SourcePolicy
from packages.core.enums import ResolutionStatus
from packages.ingestion.filters import detect_language
from packages.llm.interfaces import TaskType
from packages.llm.schemas.evidence import (
    ContextBudget,
    EvidenceItem,
    EvidencePacket,
    EvidenceType,
    RepositoryScope,
    TargetSymbol,
)
from packages.llm.tools.dependencies import (
    DependenciesRequest,
    ImpactRequest,
    MetricsRequest,
    PathRequest,
    RelationshipOut,
    SymbolRequest,
)
from packages.llm.tools.registry import ToolContext, ToolRegistry
from packages.llm.tools.symbols import GetSourceRequest, SymbolRef
from packages.storage.models.core import RepositoryRow, RevisionRow
from packages.storage.repositories.core import ReferenceStore, SymbolStore

RETRIEVAL_STRATEGY_VERSION = "deterministic-graph-v1"


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class EvidenceBuilder:
    """Accumulates evidence items under a token budget. Items are added in priority order; once
    the budget is exhausted, further items are counted as omitted."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.items: list[EvidenceItem] = []
        self.limitations: list[str] = []
        self._seen: set[tuple] = set()
        self._tokens = 0
        self._omitted = 0
        self._counter = 0

    def _next_id(self, prefix: str) -> str:
        self._counter += 1
        return f"ev-{prefix}-{self._counter}"

    def add(self, item_type: EvidenceType, *, dedupe_key: tuple, prefix: str, **fields: Any) -> EvidenceItem | None:
        if dedupe_key in self._seen:
            return None
        data = fields.get("data", {})
        tokens = estimate_tokens(str(data)) + 20
        if (
            len(self.items) >= self.settings.llm_max_evidence_items
            or self._tokens + tokens > self.settings.llm_context_budget_tokens
        ):
            self._omitted += 1
            return None
        self._seen.add(dedupe_key)
        item = EvidenceItem(evidence_id=self._next_id(prefix), type=item_type, estimated_tokens=tokens, **fields)
        self.items.append(item)
        self._tokens += tokens
        return item

    def limitation(self, text: str) -> None:
        if text not in self.limitations:
            self.limitations.append(text)

    def budget(self) -> ContextBudget:
        return ContextBudget(
            selected_items=len(self.items),
            omitted_items=self._omitted,
            estimated_tokens=self._tokens,
            budget_tokens=self.settings.llm_context_budget_tokens,
            truncated=self._omitted > 0,
        )

    # -- typed helpers -----------------------------------------------------------------------

    def add_symbol(self, ref: SymbolRef, *, role: str) -> EvidenceItem | None:
        return self.add(
            EvidenceType.SYMBOL,
            dedupe_key=("symbol", ref.symbol_version_id),
            prefix="sym",
            file_path=ref.file_path,
            start_line=ref.start_line,
            end_line=ref.end_line,
            symbol_version_id=ref.symbol_version_id,
            symbol=ref.qualified_name,
            data={"kind": ref.kind, "signature": ref.signature, "package": ref.package, "role": role},
        )

    def add_edge(self, rel: RelationshipOut, *, depth: int | None = None) -> EvidenceItem | None:
        d = depth if depth is not None else rel.depth
        return self.add(
            EvidenceType.DEPENDENCY_EDGE,
            dedupe_key=("edge", rel.edge_id),
            prefix="edge",
            file_path=rel.site_file_path,
            start_line=rel.site_start_line,
            end_line=rel.site_end_line,
            symbol_version_id=rel.source_symbol_version_id,
            symbol=rel.source,
            data={
                "source": rel.source,
                "target": rel.target,
                "relationship": rel.relationship.value,
                "resolution_status": rel.resolution_status,
                "confidence": rel.confidence,
                "depth": d,
                "direct": d == 1,
                "target_symbol_version_id": str(rel.target_symbol_version_id),
            },
        )

    def add_source(self, ref: SymbolRef, content: str, start: int, end: int, *, truncated: bool) -> EvidenceItem | None:
        policy = self.settings.llm_source_policy
        redacted = policy is not SourcePolicy.SOURCE_ALLOWED
        if redacted:
            self.limitation(
                "Source snippets were redacted by policy (METADATA_ONLY); explanations rely on structure only."
            )
        lines = content.splitlines()
        if len(lines) > self.settings.llm_max_snippet_lines:
            lines = lines[: self.settings.llm_max_snippet_lines]
            end = start + len(lines) - 1
            truncated = True
        return self.add(
            EvidenceType.SOURCE_SNIPPET,
            dedupe_key=("source", ref.symbol_version_id, start, end),
            prefix="src",
            file_path=ref.file_path,
            start_line=start,
            end_line=end,
            symbol_version_id=ref.symbol_version_id,
            symbol=ref.qualified_name,
            untrusted_content=not redacted,
            redacted=redacted,
            data={
                "content": "[REDACTED BY POLICY]" if redacted else "\n".join(lines),
                "truncated": truncated,
                "language": detect_language(ref.file_path).value,
            },
        )

    def add_unresolved(self, ref_row, file_path: str, source_symbol: str) -> EvidenceItem | None:  # noqa: ANN001
        allow_source = self.settings.llm_source_policy is SourcePolicy.SOURCE_ALLOWED
        return self.add(
            EvidenceType.UNRESOLVED_REFERENCE,
            dedupe_key=("ref", ref_row.id),
            prefix="unres",
            file_path=file_path,
            start_line=ref_row.start_line,
            end_line=ref_row.end_line,
            symbol_version_id=ref_row.source_symbol_version_id,
            symbol=source_symbol,
            untrusted_content=allow_source,
            redacted=not allow_source,
            data={
                "text": ref_row.text[:200] if allow_source else "[REDACTED BY POLICY]",
                "reference_kind": ref_row.reference_kind,
                "resolution_status": ref_row.resolution_status,
                "reason": (ref_row.evidence or {}).get("strategy"),
            },
        )


def _scope(repo: RepositoryRow, revision: RevisionRow) -> RepositoryScope:
    return RepositoryScope(
        repository_id=repo.id,
        repository_name=repo.name,
        revision_id=revision.id,
        commit_sha=revision.commit_sha,
        analysis_run_id=revision.analysis_run_id,
    )


def _target(ref: SymbolRef) -> TargetSymbol:
    return TargetSymbol(
        symbol_id=ref.symbol_id,
        symbol_version_id=ref.symbol_version_id,
        qualified_name=ref.qualified_name,
        kind=ref.kind,
        file_path=ref.file_path,
        start_line=ref.start_line,
        end_line=ref.end_line,
        signature=ref.signature,
    )


class ContextBuilder:
    """Builds task-specific packets by calling registry tools (never storage directly)."""

    def __init__(self, registry: ToolRegistry, ctx: ToolContext, repo: RepositoryRow, settings: Settings) -> None:
        self.registry = registry
        self.ctx = ctx
        self.repo = repo
        self.settings = settings

    def _tool(self, name: str, payload: Any) -> Any:
        return self.registry.invoke(self.ctx, name, payload)

    def _resolve(self, symbol_id: uuid.UUID) -> SymbolRef:
        from packages.llm.tools.symbols import ResolveSymbolRequest

        res = self._tool("resolve_symbol", ResolveSymbolRequest(symbol_id=symbol_id))
        if res.status != "RESOLVED" or res.match is None:
            from packages.core.exceptions import SymbolNotFoundError

            raise SymbolNotFoundError(f"symbol {symbol_id} not found in revision {self.ctx.revision.id}")
        return res.match

    def _add_source_for(self, b: EvidenceBuilder, ref: SymbolRef, *, max_lines: int) -> None:
        if self.settings.llm_source_policy is not SourcePolicy.SOURCE_ALLOWED:
            b.add_source(ref, "", ref.start_line, ref.end_line, truncated=False)
            return
        src = self._tool("get_symbol_source", GetSourceRequest(symbol_id=ref.symbol_version_id, max_lines=max_lines))
        b.add_source(ref, src.content, src.start_line, src.end_line, truncated=src.truncated)

    def _add_unresolved(self, b: EvidenceBuilder, ref: SymbolRef, limit: int = 8) -> None:
        store = ReferenceStore(self.ctx.session)
        source_ids = [ref.symbol_version_id]
        if ref.kind in {"CLASS", "INTERFACE", "ENUM"}:
            source_ids += [c.id for c in SymbolStore(self.ctx.session).children(ref.symbol_version_id)]
        refs = [r for sid in source_ids for r in store.for_source(self.ctx.revision.id, sid)]
        unresolved = [
            r
            for r in refs
            if r.resolution_status
            in {ResolutionStatus.UNRESOLVED, ResolutionStatus.AMBIGUOUS, ResolutionStatus.EXTERNAL}
            and r.reference_kind == "CALL"
        ]
        for r in unresolved[:limit]:
            b.add_unresolved(r, ref.file_path, ref.qualified_name)
        if unresolved:
            b.limitation(f"{len(unresolved)} call(s) from {ref.qualified_name} are unresolved, ambiguous, or external.")

    def _finish(
        self,
        b: EvidenceBuilder,
        task: TaskType,
        target: SymbolRef | None,
        *,
        secondary: SymbolRef | None = None,
        question: str | None = None,
    ) -> EvidencePacket:
        return EvidencePacket(
            packet_id=f"packet-{uuid.uuid4().hex[:12]}",
            task_type=task,
            repository=_scope(self.repo, self.ctx.revision),
            target=_target(target) if target else None,
            secondary_target=_target(secondary) if secondary else None,
            question=question,
            evidence=b.items,
            limitations=b.limitations,
            context_budget=b.budget(),
            retrieval_strategy_version=RETRIEVAL_STRATEGY_VERSION,
            source_policy=self.settings.llm_source_policy.value,
        )

    # -- packets -------------------------------------------------------------------------------

    def dependency_explanation(
        self,
        symbol_id: uuid.UUID,
        *,
        secondary_symbol_id: uuid.UUID | None = None,
        depth: int = 2,
        include_callers: bool = True,
        question: str | None = None,
    ) -> EvidencePacket:
        b = EvidenceBuilder(self.settings)
        target = self._resolve(symbol_id)
        b.add_symbol(target, role="target")
        self._add_source_for(b, target, max_lines=self.settings.llm_max_snippet_lines)

        direct = self._tool(
            "get_dependencies", DependenciesRequest(symbol_id=target.symbol_version_id, depth=1, limit=60)
        )
        for rel in direct.relationships:
            b.add_edge(rel, depth=1)
        if direct.truncated:
            b.limitation("Direct dependency list was truncated.")

        secondary = None
        if secondary_symbol_id is not None:
            secondary = self._resolve(secondary_symbol_id)
            b.add_symbol(secondary, role="secondary_target")
            path = self._tool(
                "find_dependency_path",
                PathRequest(source_symbol_id=target.symbol_version_id, target_symbol_id=secondary.symbol_version_id),
            )
            if path.found:
                b.add(
                    EvidenceType.DEPENDENCY_PATH,
                    dedupe_key=("path", target.symbol_version_id, secondary.symbol_version_id),
                    prefix="path",
                    symbol=target.qualified_name,
                    symbol_version_id=target.symbol_version_id,
                    data={
                        "from": target.qualified_name,
                        "to": secondary.qualified_name,
                        "steps": [f"{r.source} {r.relationship.value} {r.target}" for r in path.path],
                        "length": len(path.path),
                    },
                )
                for rel in path.path:
                    b.add_edge(rel, depth=rel.depth)
            else:
                b.limitation(
                    f"No dependency path found from {target.qualified_name} to {secondary.qualified_name} within the graph."
                )
            self._add_source_for(b, secondary, max_lines=self.settings.llm_max_snippet_lines // 2)

        # Source for the most relevant direct dependency targets (bounded).
        targets_seen: set[str] = set()
        for rel in direct.relationships[:8]:
            tid = str(rel.target_symbol_version_id)
            if tid in targets_seen or rel.relationship.value not in {"CALLS", "USES", "IMPLEMENTS", "EXTENDS"}:
                continue
            targets_seen.add(tid)
            try:
                dep = self._resolve(rel.target_symbol_version_id)
            except Exception:  # noqa: BLE001
                continue
            b.add_symbol(dep, role="dependency")
            if dep.kind in {"FUNCTION", "METHOD", "CONSTRUCTOR"}:
                self._add_source_for(b, dep, max_lines=40)

        if depth > 1:
            trans = self._tool(
                "get_dependencies",
                DependenciesRequest(symbol_id=target.symbol_version_id, depth=min(depth, 4), limit=80),
            )
            for rel in trans.relationships:
                if rel.depth > 1:
                    b.add_edge(rel, depth=rel.depth)
            if trans.truncated:
                b.limitation("Transitive dependency traversal was truncated.")

        if include_callers:
            callers = self._tool("get_callers", SymbolRequest(symbol_id=target.symbol_version_id))
            for rel in callers.relationships[:10]:
                b.add_edge(rel, depth=1)

        self._add_unresolved(b, target)
        return self._finish(b, TaskType.DEPENDENCY_EXPLANATION, target, secondary=secondary, question=question)

    def symbol_explanation(self, symbol_id: uuid.UUID, *, question: str | None = None) -> EvidencePacket:
        b = EvidenceBuilder(self.settings)
        target = self._resolve(symbol_id)
        b.add_symbol(target, role="target")
        self._add_source_for(b, target, max_lines=self.settings.llm_max_snippet_lines)
        sv = SymbolStore(self.ctx.session).get_version(target.symbol_version_id)
        if sv.parent_symbol_version_id:
            parent = self._resolve(sv.parent_symbol_version_id)
            b.add_symbol(parent, role="enclosing_type")
        callees = self._tool("get_callees", SymbolRequest(symbol_id=target.symbol_version_id))
        for rel in callees.relationships[:12]:
            b.add_edge(rel, depth=1)
        for rel in callees.relationships[:4]:
            try:
                dep = self._resolve(rel.target_symbol_version_id)
            except Exception:  # noqa: BLE001
                continue
            if dep.kind in {"FUNCTION", "METHOD", "CONSTRUCTOR"}:
                self._add_source_for(b, dep, max_lines=30)
        callers = self._tool("get_callers", SymbolRequest(symbol_id=target.symbol_version_id))
        for rel in callers.relationships[:8]:
            b.add_edge(rel, depth=1)
        deps = self._tool(
            "get_dependencies", DependenciesRequest(symbol_id=target.symbol_version_id, depth=1, limit=30)
        )
        for rel in deps.relationships:
            if rel.relationship.value != "CALLS":
                b.add_edge(rel, depth=1)
        self._add_unresolved(b, target)
        return self._finish(b, TaskType.SYMBOL_EXPLANATION, target, question=question)

    def architecture_explanation(self, *, question: str | None = None, top: int = 12) -> EvidencePacket:
        b = EvidenceBuilder(self.settings)
        m = self._tool("get_graph_metrics", MetricsRequest(top=top))
        b.add(
            EvidenceType.GRAPH_METRIC,
            dedupe_key=("overview",),
            prefix="metric",
            data={
                "summary": f"{m.type_count} top-level types, {m.type_edge_count} type-level dependency edges, {m.package_count} packages",
                "algorithm_version": m.algorithm_version,
                "edge_policy": m.edge_policy,
            },
        )
        for p in m.packages:
            b.add(
                EvidenceType.GRAPH_METRIC,
                dedupe_key=("pkg", p.package),
                prefix="pkg",
                data={
                    "summary": f"package {p.package}: types={p.type_count} Ca={p.afferent_coupling} Ce={p.efferent_coupling} I={p.instability}",
                    "package": p.package,
                    "type_count": p.type_count,
                    "afferent_coupling": p.afferent_coupling,
                    "efferent_coupling": p.efferent_coupling,
                    "instability": p.instability,
                    "in_cycle": p.in_cycle,
                },
            )
        for t in m.types:
            b.add(
                EvidenceType.GRAPH_METRIC,
                dedupe_key=("type", t.symbol_version_id),
                prefix="type",
                symbol=t.qualified_name,
                symbol_version_id=t.symbol_version_id,
                data={
                    "summary": f"{t.qualified_name}: fan_in={t.fan_in} fan_out={t.fan_out} pagerank={t.pagerank} betweenness={t.betweenness}",
                    "fan_in": t.fan_in,
                    "fan_out": t.fan_out,
                    "pagerank": t.pagerank,
                    "betweenness": t.betweenness,
                    "in_cycle": t.in_cycle,
                    "package": t.package,
                },
            )
        for c in m.cycles:
            b.add(
                EvidenceType.CYCLE,
                dedupe_key=("cycle", c.level, tuple(c.members)),
                prefix="cycle",
                data={"summary": f"{c.level} cycle: {' -> '.join(c.members)}", "level": c.level, "members": c.members},
            )
        if not m.cycles:
            b.add(
                EvidenceType.CYCLE,
                dedupe_key=("nocycle",),
                prefix="cycle",
                data={"summary": "No dependency cycles detected", "level": "NONE", "members": []},
            )
        # Package-to-package flow derived from the type metrics is not enough; add explicit edges.
        for pkg_edge in self._package_edges():
            b.add(
                EvidenceType.DEPENDENCY_EDGE,
                dedupe_key=("pkgedge", pkg_edge[0], pkg_edge[1]),
                prefix="pkgedge",
                data={
                    "source": pkg_edge[0],
                    "target": pkg_edge[1],
                    "relationship": "DEPENDS_ON",
                    "resolution_status": "RESOLVED",
                    "depth": 1,
                    "direct": True,
                    "weight": pkg_edge[2],
                    "level": "PACKAGE",
                },
            )
        b.limitation(
            "Only indexed source is represented; runtime dispatch, reflection, framework wiring, and external "
            "libraries may not be represented."
        )
        return self._finish(b, TaskType.ARCHITECTURE_EXPLANATION, None, question=question)

    def _package_edges(self) -> list[tuple[str, str, int]]:
        from packages.graph.service import GraphService

        pg = GraphService(self.ctx.session).graph(self.ctx.revision).package_level_graph()
        return sorted(((s, t, d["weight"]) for s, t, d in pg.edges(data=True)), key=lambda x: (-x[2], x[0], x[1]))[:40]

    def impact_explanation(
        self, symbol_id: uuid.UUID, *, depth: int = 3, question: str | None = None
    ) -> EvidencePacket:
        b = EvidenceBuilder(self.settings)
        target = self._resolve(symbol_id)
        b.add_symbol(target, role="target")
        self._add_source_for(b, target, max_lines=40)
        impact = self._tool(
            "get_impact_analysis", ImpactRequest(symbol_id=target.symbol_version_id, depth=min(depth, 4), limit=200)
        )
        for n in [*impact.direct, *impact.transitive]:
            b.add(
                EvidenceType.IMPACT_NODE,
                dedupe_key=("impact", n.symbol_version_id),
                prefix="impact",
                file_path=n.file_path,
                start_line=n.start_line,
                end_line=n.end_line,
                symbol_version_id=n.symbol_version_id,
                symbol=n.qualified_name,
                data={
                    "summary": f"{n.qualified_name} (depth {n.depth} via {n.via_relationship.value})",
                    "depth": n.depth,
                    "direct": n.depth == 1,
                    "via_relationship": n.via_relationship.value,
                    "kind": n.kind,
                },
            )
        if impact.truncated:
            b.limitation("Impact traversal was truncated at the configured limit.")
        b.limitation(
            "Impact is a static potentially-affected set under edge policy "
            f"{', '.join(impact.edge_types)}; it is not a guarantee of runtime breakage."
        )
        self._add_unresolved(b, target)
        return self._finish(b, TaskType.IMPACT_EXPLANATION, target, question=question)


def packet_to_evidence_list(items: Iterable[EvidenceItem]) -> list[dict[str, Any]]:
    return [i.model_dump(mode="json") for i in items]
