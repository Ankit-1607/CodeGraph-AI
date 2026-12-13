"""Deterministic static analysis: custom Tree-sitter based Java rules normalized into findings.

External analyzers (PMD, SpotBugs) require a JVM and build metadata; they plug into the same
`Finding` normalization when added. Nothing here executes repository code.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

import tree_sitter_java
from sqlalchemy import select
from sqlalchemy.orm import Session
from tree_sitter import Language as TSLanguage
from tree_sitter import Node, Parser

from packages.core.enums import Language, SymbolKind
from packages.graph.builder import RevisionGraph
from packages.graph.loader import load_revision_graph, load_type_dependencies
from packages.graph.metrics import dependency_cycles
from packages.ingestion.filters import detect_language
from packages.storage.models.analysis import FindingRow
from packages.storage.models.core import FileRow, SymbolVersionRow
from packages.storage.repositories.core import FileStore

TOOL_NAME = "codegraph-java-rules"
TOOL_VERSION = "1"

THRESHOLDS = {
    "METHOD_TOO_LONG": 50,  # lines
    "TOO_MANY_PARAMETERS": 5,
    "HIGH_CYCLOMATIC_COMPLEXITY": 10,
    "GOD_CLASS_METHODS": 20,
    "GOD_CLASS_FAN_OUT": 12,
}

_DECISION_NODES = {
    "if_statement",
    "for_statement",
    "enhanced_for_statement",
    "while_statement",
    "do_statement",
    "catch_clause",
    "ternary_expression",
    "switch_label",
    "conditional_expression",
}
_BOOL_OPS = {b"&&", b"||"}


@dataclass
class Finding:
    rule_id: str
    severity: str  # INFO | WARNING | ERROR
    title: str
    description: str
    file_path: str
    start_line: int
    end_line: int
    evidence: dict
    symbol_version_id: uuid.UUID | None
    file_id: uuid.UUID | None
    suggestion: str | None = None
    confidence: float = 1.0


_parser: Parser | None = None


def _get_parser() -> Parser:
    global _parser
    if _parser is None:
        _parser = Parser(TSLanguage(tree_sitter_java.language()))
    return _parser


def cyclomatic_complexity(method_source: str) -> tuple[int, list[tuple[int, int]]]:
    """1 + decision points; returns (complexity, empty catch block line ranges)."""
    tree = _get_parser().parse(method_source.encode("utf-8"))
    complexity = 1
    empty_catches: list[tuple[int, int]] = []
    stack = [tree.root_node]
    while stack:
        node: Node = stack.pop()
        if node.type in _DECISION_NODES:
            if node.type == "switch_label" and node.text and node.text.startswith(b"default"):
                pass
            else:
                complexity += 1
        elif node.type == "binary_expression":
            op = node.child_by_field_name("operator")
            if op is not None and op.text in _BOOL_OPS:
                complexity += 1
        if node.type == "catch_clause":
            body = node.child_by_field_name("body")
            if body is not None and not body.named_children:
                empty_catches.append((node.start_point[0], node.end_point[0]))
        stack.extend(node.named_children)
    return complexity, empty_catches


def analyze_symbols(
    versions: Sequence[SymbolVersionRow],
    file_paths: dict[uuid.UUID, str],
    fan_out_by_type: dict[uuid.UUID, int],
    cycle_members: set[uuid.UUID],
) -> list[Finding]:
    findings: list[Finding] = []
    children_count: dict[uuid.UUID, int] = {}
    for v in versions:
        if v.parent_symbol_version_id and v.kind == SymbolKind.METHOD:
            children_count[v.parent_symbol_version_id] = children_count.get(v.parent_symbol_version_id, 0) + 1

    for v in versions:
        path = file_paths.get(v.file_id, "")
        if v.kind in {SymbolKind.METHOD, SymbolKind.CONSTRUCTOR}:
            length = v.end_line - v.start_line + 1
            if length > THRESHOLDS["METHOD_TOO_LONG"]:
                findings.append(
                    Finding(
                        "METHOD_TOO_LONG",
                        "WARNING",
                        f"{v.name} is {length} lines long",
                        f"Methods longer than {THRESHOLDS['METHOD_TOO_LONG']} lines are harder to understand and test.",
                        path,
                        v.start_line,
                        v.end_line,
                        {"lines": length, "threshold": THRESHOLDS["METHOD_TOO_LONG"]},
                        v.id,
                        v.file_id,
                        "Extract cohesive steps into smaller private methods.",
                    )
                )
            params = (v.metadata_ or {}).get("parameter_types") or []
            if len(params) > THRESHOLDS["TOO_MANY_PARAMETERS"]:
                findings.append(
                    Finding(
                        "TOO_MANY_PARAMETERS",
                        "WARNING",
                        f"{v.name} takes {len(params)} parameters",
                        "Long parameter lists are error-prone at call sites and often indicate a missing "
                        "parameter object.",
                        path,
                        v.start_line,
                        v.start_line,
                        {"parameters": len(params), "threshold": THRESHOLDS["TOO_MANY_PARAMETERS"]},
                        v.id,
                        v.file_id,
                        "Introduce a parameter object or builder.",
                    )
                )
            if v.source_text and detect_language(path) is Language.JAVA:
                cc, empty_catches = cyclomatic_complexity(v.source_text)
                if cc > THRESHOLDS["HIGH_CYCLOMATIC_COMPLEXITY"]:
                    findings.append(
                        Finding(
                            "HIGH_CYCLOMATIC_COMPLEXITY",
                            "WARNING",
                            f"{v.name} has cyclomatic complexity {cc}",
                            "High complexity increases the number of paths to test and the chance of defects.",
                            path,
                            v.start_line,
                            v.end_line,
                            {"cyclomatic_complexity": cc, "threshold": THRESHOLDS["HIGH_CYCLOMATIC_COMPLEXITY"]},
                            v.id,
                            v.file_id,
                            "Split branches into helper methods or simplify the control flow.",
                        )
                    )
                for rel_start, rel_end in empty_catches:
                    findings.append(
                        Finding(
                            "EMPTY_CATCH_BLOCK",
                            "WARNING",
                            f"Empty catch block in {v.name}",
                            "Swallowing exceptions hides failures and makes debugging difficult.",
                            path,
                            v.start_line + rel_start,
                            v.start_line + rel_end,
                            {"relative_line": rel_start},
                            v.id,
                            v.file_id,
                            "Handle, log, or rethrow the exception.",
                        )
                    )
        elif v.kind in {SymbolKind.CLASS, SymbolKind.INTERFACE, SymbolKind.ENUM}:
            methods = children_count.get(v.id, 0)
            fan_out = fan_out_by_type.get(v.id, 0)
            if methods > THRESHOLDS["GOD_CLASS_METHODS"] or fan_out > THRESHOLDS["GOD_CLASS_FAN_OUT"]:
                findings.append(
                    Finding(
                        "GOD_CLASS",
                        "WARNING",
                        f"{v.name} has {methods} methods and depends on {fan_out} types",
                        "Classes with many responsibilities are hard to change safely.",
                        path,
                        v.start_line,
                        v.end_line,
                        {"methods": methods, "fan_out": fan_out},
                        v.id,
                        v.file_id,
                        "Split responsibilities along the clusters of methods that share fields.",
                    )
                )
            if v.id in cycle_members:
                findings.append(
                    Finding(
                        "CYCLIC_DEPENDENCY",
                        "INFO",
                        f"{v.name} participates in a dependency cycle",
                        "Types in a cycle cannot be understood, tested, or released independently.",
                        path,
                        v.start_line,
                        v.start_line,
                        {"level": "TYPE"},
                        v.id,
                        v.file_id,
                        "Break the cycle with an interface or by moving the shared concept.",
                    )
                )
    return findings


def analyze_files(files: Sequence[FileRow]) -> list[Finding]:
    findings: list[Finding] = []
    for f in files:
        if f.parse_status in {"PARTIAL", "FAILED"}:
            first = (f.diagnostics or [{}])[0]
            loc = first.get("location") or {}
            findings.append(
                Finding(
                    "SYNTAX_ERROR",
                    "ERROR",
                    f"{f.path.rsplit('/', 1)[-1]} did not parse cleanly",
                    f"Parse status {f.parse_status}: {first.get('message', 'syntax error')}",
                    f.path,
                    loc.get("start_line", 1),
                    loc.get("end_line", 1),
                    {"parse_status": f.parse_status, "diagnostics": len(f.diagnostics or [])},
                    None,
                    f.id,
                    "Fix the syntax error so the file can be fully analyzed.",
                )
            )
    return findings


def analyze_revision(
    session: Session, repository_id: uuid.UUID, revision_id: uuid.UUID, *,
    graph: RevisionGraph | None = None, batch_files: int = 0,
) -> dict[str, object]:
    if batch_files:
        types = load_type_dependencies(session, revision_id)
        batches = FileStore(session).with_symbols_in_batches(revision_id, batch_files)
    else:
        types = (graph if graph is not None else load_revision_graph(session, revision_id)).type_level_graph()
        versions = session.scalars(select(SymbolVersionRow).where(SymbolVersionRow.revision_id == revision_id)).all()
        files = FileStore(session).list(revision_id)
        batches = iter(((files, versions),))
    fan_out = {node: types.out_degree(node) for node in types}
    cycle_members = {node for cycle in dependency_cycles(types) for node in cycle}
    by_rule: Counter[str] = Counter()
    for files, versions in batches:
        file_paths = {f.id: f.path for f in files}
        findings = analyze_symbols(versions, file_paths, fan_out, cycle_members) + analyze_files(files)
        _persist_findings(session, repository_id, revision_id, findings)
        by_rule.update(f.rule_id for f in findings)
    return {
        "findings": by_rule.total(), "findings_by_rule": dict(by_rule),
        "static_analysis_tool": f"{TOOL_NAME}@{TOOL_VERSION}",
    }


def _persist_findings(
    session: Session, repository_id: uuid.UUID, revision_id: uuid.UUID, findings: list[Finding]
) -> None:
    rows = [
        FindingRow(
            repository_id=repository_id,
            revision_id=revision_id,
            file_id=f.file_id,
            symbol_version_id=f.symbol_version_id,
            source="CUSTOM_RULE",
            tool_name=TOOL_NAME,
            tool_version=TOOL_VERSION,
            rule_id=f.rule_id,
            severity=f.severity,
            title=f.title,
            description=f.description,
            file_path=f.file_path,
            start_line=f.start_line,
            end_line=f.end_line,
            evidence=f.evidence,
            confidence=f.confidence,
            suggestion=f.suggestion,
        )
        for f in findings
    ]
    session.add_all(rows)
    session.flush()
