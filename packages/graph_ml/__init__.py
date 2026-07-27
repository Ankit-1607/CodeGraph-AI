"""Graph-ML research layer (experimental, not in the query path).

Exports a node feature matrix and edge index for a revision so PyTorch Geometric experiments can
start from deterministic, documented features. Also provides a non-learned baseline (feature
cosine similarity) that any GNN must beat before it earns a place in the product.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from packages.core.enums import SymbolKind
from packages.graph.builder import TYPE_KINDS, RevisionGraph
from packages.graph.metrics import compute_architecture_metrics
from packages.storage.models.analysis import FindingRow, GitFileChangeRow

FEATURE_NAMES = [
    "lines_of_code",
    "fan_in",
    "fan_out",
    "pagerank",
    "betweenness",
    "in_cycle",
    "method_count",
    "finding_count",
    "change_count",
    "is_interface",
    "is_enum",
]
EDGE_TYPE_INDEX = {"CALLS": 0, "USES": 1, "IMPORTS": 2, "EXTENDS": 3, "IMPLEMENTS": 4, "OVERRIDES": 5}
DATASET_VERSION = "1"


@dataclass
class GraphDataset:
    revision_id: uuid.UUID
    node_ids: list[uuid.UUID]
    node_names: list[str]
    feature_names: list[str]
    x: list[list[float]]  # [num_nodes, num_features], min-max scaled per feature
    edge_index: list[list[int]]  # [2, num_edges]
    edge_type: list[int]
    dataset_version: str = DATASET_VERSION
    notes: list[str] = field(default_factory=list)

    def to_pyg(self):  # noqa: ANN201 - optional dependency
        try:
            import torch
            from torch_geometric.data import Data
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError("install torch + torch_geometric to build a PyG Data object") from exc
        return Data(
            x=torch.tensor(self.x, dtype=torch.float),
            edge_index=torch.tensor(self.edge_index, dtype=torch.long),
            edge_type=torch.tensor(self.edge_type, dtype=torch.long),
        )


def build_type_level_dataset(session: Session, graph: RevisionGraph, repository_id: uuid.UUID) -> GraphDataset:
    """One node per top-level type; edges are collapsed dependency edges with a type label."""
    metrics = compute_architecture_metrics(graph)
    by_id = {m.symbol_version_id: m for m in metrics.type_metrics}
    nodes = [
        n
        for n in graph.nodes.values()
        if n.kind in TYPE_KINDS and graph.owning_type(n.symbol_version_id) == n.symbol_version_id
    ]
    nodes.sort(key=lambda n: n.qualified_name)
    index = {n.symbol_version_id: i for i, n in enumerate(nodes)}

    method_counts = {
        n.symbol_version_id: sum(
            1 for c in graph.descendants(n.symbol_version_id) if graph.node(c).kind is SymbolKind.METHOD
        )
        for n in nodes
    }
    findings = dict(
        session.execute(
            select(FindingRow.symbol_version_id, func.count())
            .where(FindingRow.revision_id == graph.revision_id)
            .group_by(FindingRow.symbol_version_id)
        ).all()
    )
    changes = dict(
        session.execute(
            select(GitFileChangeRow.path, func.count())
            .where(GitFileChangeRow.repository_id == repository_id)
            .group_by(GitFileChangeRow.path)
        ).all()
    )

    raw: list[list[float]] = []
    for n in nodes:
        m = by_id.get(n.symbol_version_id)
        member_findings = sum(
            findings.get(c, 0) for c in [n.symbol_version_id, *graph.descendants(n.symbol_version_id)]
        )
        raw.append(
            [
                float(n.end_line - n.start_line + 1),
                float(m.fan_in if m else 0),
                float(m.fan_out if m else 0),
                float(m.pagerank if m else 0.0),
                float(m.betweenness if m else 0.0),
                float(m.in_cycle if m else False),
                float(method_counts[n.symbol_version_id]),
                float(member_findings),
                float(changes.get(n.file_path, 0)),
                float(n.kind is SymbolKind.INTERFACE),
                float(n.kind is SymbolKind.ENUM),
            ]
        )
    x = _min_max_scale(raw)

    src: list[int] = []
    dst: list[int] = []
    etype: list[int] = []
    tg = graph.type_level_graph()
    for s, t in tg.edges:
        if s in index and t in index:
            src.append(index[s])
            dst.append(index[t])
            etype.append(EDGE_TYPE_INDEX["USES"])
    for e in graph.edges.values():
        if e.edge_type.value not in EDGE_TYPE_INDEX:
            continue
        s, t = graph.owning_type(e.source_symbol_version_id), graph.owning_type(e.target_symbol_version_id)
        if s != t and s in index and t in index and e.edge_type.value != "USES":
            src.append(index[s])
            dst.append(index[t])
            etype.append(EDGE_TYPE_INDEX[e.edge_type.value])

    return GraphDataset(
        revision_id=graph.revision_id,
        node_ids=[n.symbol_version_id for n in nodes],
        node_names=[n.qualified_name for n in nodes],
        feature_names=list(FEATURE_NAMES),
        x=x,
        edge_index=[src, dst],
        edge_type=etype,
        notes=[
            "Features are min-max scaled per column.",
            "Git change_count is 0 when no history is indexed.",
            "No labels are provided; defect prediction requires a defensible labelled dataset.",
        ],
    )


def _min_max_scale(rows: list[list[float]]) -> list[list[float]]:
    if not rows:
        return []
    cols = list(zip(*rows, strict=True))
    mins = [min(c) for c in cols]
    maxs = [max(c) for c in cols]
    return [[(v - mn) / (mx - mn) if mx > mn else 0.0 for v, mn, mx in zip(r, mins, maxs, strict=True)] for r in rows]


def baseline_similar_types(dataset: GraphDataset, node_index: int, *, top: int = 5) -> list[tuple[str, float]]:
    """Non-learned baseline: cosine similarity over structural features."""

    def cos(a: list[float], b: list[float]) -> float:
        na = math.sqrt(sum(x * x for x in a)) or 1.0
        nb = math.sqrt(sum(x * x for x in b)) or 1.0
        return sum(x * y for x, y in zip(a, b, strict=True)) / (na * nb)

    target = dataset.x[node_index]
    scored = [(dataset.node_names[i], round(cos(target, row), 4)) for i, row in enumerate(dataset.x) if i != node_index]
    scored.sort(key=lambda s: -s[1])
    return scored[:top]
