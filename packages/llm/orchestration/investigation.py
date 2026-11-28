"""Bounded investigation of an indexed snapshot; no access to a live checkout."""

from __future__ import annotations

import difflib
import re
import time
import uuid
from typing import TYPE_CHECKING

from packages.embeddings import tokenize
from packages.git_intelligence import history_for_path
from packages.llm.interfaces import TaskType
from packages.llm.orchestration.context_builder import EvidenceBuilder
from packages.llm.orchestration.query_router import RoutingDecision
from packages.llm.orchestration.response_validator import validate_explanation
from packages.llm.schemas.evidence import EvidencePacket, EvidenceType
from packages.llm.schemas.responses import Confidence, InvestigationOutput
from packages.llm.tools.dependencies import SymbolRequest
from packages.llm.tools.findings import FindingsRequest
from packages.retrieval.service import RetrievalService

if TYPE_CHECKING:
    from packages.llm.orchestration.query_service import Answer, QueryService
    from packages.llm.orchestration.response_validator import ValidationReport


async def investigate(
    svc: QueryService, repository_id: uuid.UUID, revision_id: uuid.UUID | None, *,
    kind: str, details: dict[str, str], query: str, target_symbol_id: uuid.UUID | None,
) -> Answer:
    started = time.perf_counter()
    missing = []
    if kind == "bug" and len(details.get("PDF text", "")) < 80:
        for field, label in (("Expected behavior", "expected behavior"), ("Actual behavior", "actual behavior")):
            if len(details.get(field, "").strip()) < 8:
                missing.append(label)
        if not (details.get("Reproduction or evidence") or details.get("PDF text")):
            missing.append("reproduction steps, a failing test or a stack trace")
    elif kind == "feature" and max(len(details.get("Expected behavior", "")), len(details.get("PDF text", ""))) < 12:
        missing.append("the intended behavior and how to tell if it works")
    if missing:
        answer = svc._clarification(
            repository_id, revision_id, "", RoutingDecision(TaskType.INVESTIGATION, "Missing report details", False),
        )
        answer.task_type = TaskType.INVESTIGATION
        answer.clarification = {"hint": "Provide " + "; ".join(missing) + "."}
        return answer

    builder, ctx = svc._context(repository_id, revision_id)
    b = EvidenceBuilder(svc.settings)
    target = builder._resolve(target_symbol_id) if target_symbol_id else None
    refs = [target] if target else []
    search = query
    if target is None and not search:
        search = details.get("Actual behavior") or details.get("Expected behavior") or details.get("PDF text", "")
    terms = list(dict.fromkeys(tokenize(search[:512])))[:12]
    if terms:
        matches = RetrievalService(ctx.session, svc.settings).lexical(ctx.revision, " ".join(terms), limit=3)
        refs.extend(builder._resolve(row.id) for row, _, _ in matches if not target or row.id != target.symbol_version_id)
    for ref in refs[:3]:
        b.add_symbol(ref, role="investigation_candidate")
        builder._add_source_for(b, ref, max_lines=60)
    for ref in refs[:2]:
        for direction in ("get_callers", "get_callees"):
            result = builder._tool(direction, SymbolRequest(symbol_id=ref.symbol_version_id))
            for rel in result.relationships[:3]:
                b.add_edge(rel)
        findings = builder._tool("get_static_findings", FindingsRequest(symbol_id=ref.symbol_version_id))
        for finding in findings.findings[:3]:
            b.add(
                EvidenceType.STATIC_FINDING, dedupe_key=("finding", finding.finding_id), prefix="finding",
                file_path=finding.file_path, start_line=finding.start_line, end_line=finding.end_line,
                symbol_version_id=ref.symbol_version_id, data={"summary": f"{finding.rule_id} ({finding.severity})"},
            )
        for commit, change in history_for_path(ctx.session, repository_id, ref.file_path, limit=2):
            b.add(
                EvidenceType.GIT_CHANGE, dedupe_key=("change", commit.commit_sha, ref.file_path), prefix="change",
                file_path=ref.file_path, data={"summary": f"{commit.commit_sha[:10]}: {change.change_type}"},
            )
    if not refs:
        b.limitation("No matching code. Enter a class, method or file name, or select a symbol in the explorer.")
    if any(item.type is EvidenceType.GIT_CHANGE for item in b.items):
        b.limitation("Git changes are repository-level history, not proof of what caused this behavior.")
    b.limitation("Only top-ranked candidates and bounded relationships were inspected. No code or tests were run.")
    question = f"Report type: {kind}\n" + "\n\n".join(f"{key}:\n{value}" for key, value in details.items() if value)
    packet = builder._finish(b, TaskType.INVESTIGATION, target, question=question)
    timings = {"evidence": int((time.perf_counter() - started) * 1000)}
    return await svc._run(packet, ctx, InvestigationOutput, timings, started)


def validate_investigation(
    output: InvestigationOutput, packet: EvidencePacket,
) -> tuple[InvestigationOutput, ValidationReport]:
    _, report = validate_explanation(output, packet, TaskType.INVESTIGATION)
    by_id = packet.by_id()
    seen: set[str] = set()
    diffs: list[str] = []
    for edit in output.edits:
        item = by_id.get(edit.evidence_id)
        if (
            output.confidence is Confidence.INSUFFICIENT_EVIDENCE or not item
            or packet.source_policy != "SOURCE_ALLOWED"
            or item.type is not EvidenceType.SOURCE_SNIPPET or item.redacted or item.data.get("truncated")
            or not item.start_line or not item.file_path or item.file_path in seen
            or not re.fullmatch(r"[\w./-]+\.java", item.file_path, re.ASCII)
            or any(part in {"", ".", ".."} for part in item.file_path.split("/"))
            or any(char in edit.before + edit.after for char in "\x00\r")
        ):
            report.valid = False
            report.warnings.append("A proposed edit was omitted: it did not identify a supported, unique Java source span.")
            continue
        original = item.data["content"].split("\n")
        before = edit.before.split("\n")
        after = edit.after.split("\n") if edit.after else []
        offsets = [i for i in range(len(original)) if original[i:i + len(before)] == before]
        if len(offsets) != 1 or before == after:
            report.valid = False
            report.warnings.append("A proposed edit was omitted: its original lines were not a unique exact match.")
            continue
        offset = offsets[0]
        updated = original[:offset] + after + original[offset + len(before):]
        lines = difflib.unified_diff(original, updated, f"a/{item.file_path}", f"b/{item.file_path}", lineterm="")
        delta = item.start_line - 1
        diffs.append("\n".join(_shift_hunk(line, delta) for line in lines) + "\n")
        seen.add(item.file_path)
    output._diff = "".join(diffs)
    return output, report


def _shift_hunk(line: str, delta: int) -> str:
    if not line.startswith("@@ "):
        return line
    return re.sub(r"([-+])(\d+)(?=[, ])", lambda match: f"{match[1]}{int(match[2]) + delta}", line)
