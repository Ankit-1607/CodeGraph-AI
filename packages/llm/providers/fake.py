"""Deterministic provider for tests and offline development.

Default behaviour: produce a *grounded* explanation purely from the evidence packet so
end-to-end tests exercise citation validation with realistic output. Tests may also script
exact outputs or errors.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from typing import Any

from packages.llm.interfaces import LLMError, LLMRequest, LLMResult, TaskType


class FakeLLMProvider:
    name = "fake"

    def __init__(
        self,
        *,
        model: str = "fake-model",
        scripted: list[dict[str, Any] | LLMError] | None = None,
        generator: Callable[[LLMRequest], dict[str, Any]] | None = None,
    ) -> None:
        self.model = model
        self._scripted: deque[dict[str, Any] | LLMError] = deque(scripted or [])
        self._generator = generator
        self.requests: list[LLMRequest] = []

    async def generate_structured(self, request: LLMRequest) -> LLMResult:
        started = time.perf_counter()
        self.requests.append(request)
        if self._scripted:
            item = self._scripted.popleft()
            if isinstance(item, LLMError):
                raise item
            output = item
        elif self._generator is not None:
            output = self._generator(request)
        else:
            output = grounded_output(request)
        prompt_chars = len(request.system_instruction) + len(request.user_prompt)
        return LLMResult(
            output=output,
            provider=self.name,
            model=self.model,
            input_tokens=prompt_chars // 4,
            output_tokens=len(str(output)) // 4,
            latency_ms=int((time.perf_counter() - started) * 1000),
            provider_request_id="fake-req",
        )


def grounded_output(request: LLMRequest) -> dict[str, Any]:
    """Build a schema-valid answer that only cites ids present in the packet."""
    packet = request.evidence_packet
    evidence = packet.get("evidence", [])
    by_type: dict[str, list[dict[str, Any]]] = {}
    for item in evidence:
        by_type.setdefault(item["type"], []).append(item)
    target = packet.get("target") or {}
    target_name = target.get("qualified_name", "the repository")

    if request.task_type is TaskType.CODE_REVIEW:
        severity_map = {"ERROR": "HIGH", "WARNING": "MEDIUM", "INFO": "INFO"}
        findings = []
        for f in by_type.get("STATIC_FINDING", [])[:5]:
            findings.append(
                {
                    "title": f["data"].get("title", "Finding"),
                    "severity": severity_map.get(str(f["data"].get("severity", "")).upper(), "LOW"),
                    "file_path": f["file_path"],
                    "start_line": f["start_line"],
                    "end_line": f["end_line"],
                    "symbol": f.get("symbol"),
                    "evidence_ids": [f["evidence_id"]],
                    "reasoning": f"Deterministic analyzer reported: {f['data'].get('description', '')}",
                    "suggestion": f["data"].get("suggestion"),
                    "confidence": "HIGH",
                    "hypothesis": False,
                }
            )
        return {
            "task_type": "CODE_REVIEW",
            "summary": f"Review of {target_name} based on {len(evidence)} evidence items.",
            "findings": findings,
            "limitations": list(packet.get("limitations", [])),
            "confidence": "HIGH" if findings else "INSUFFICIENT_EVIDENCE",
        }

    sections: list[dict[str, Any]] = []
    edges = by_type.get("DEPENDENCY_EDGE", [])
    direct = [e for e in edges if e["data"].get("depth", 1) == 1]
    transitive = [e for e in edges if e["data"].get("depth", 1) > 1]
    if direct:
        sections.append(
            {
                "heading": "Direct dependencies",
                "content": "; ".join(
                    f"{e['data']['source']} {e['data']['relationship']} {e['data']['target']} ({e['data']['resolution_status']})"
                    for e in direct[:10]
                ),
                "evidence_ids": [e["evidence_id"] for e in direct[:10]],
                "kind": "FACT",
            }
        )
    if transitive:
        sections.append(
            {
                "heading": "Transitive dependencies",
                "content": "; ".join(
                    f"{e['data']['source']} -> {e['data']['target']} (depth {e['data']['depth']})"
                    for e in transitive[:10]
                ),
                "evidence_ids": [e["evidence_id"] for e in transitive[:10]],
                "kind": "FACT",
            }
        )
    snippets = by_type.get("SOURCE_SNIPPET", [])
    if snippets:
        sections.append(
            {
                "heading": "How the interaction works",
                "content": f"Based on {len(snippets)} source snippet(s) for {target_name}.",
                "evidence_ids": [s["evidence_id"] for s in snippets[:6]],
                "kind": "INTERPRETATION",
            }
        )
    for etype, heading in (
        ("GRAPH_METRIC", "Measured metrics"),
        ("CYCLE", "Cycles"),
        ("IMPACT_NODE", "Potentially affected symbols"),
        ("RETRIEVAL_RESULT", "Candidate locations"),
        ("GIT_CHANGE", "Change history"),
        ("STATIC_FINDING", "Static findings"),
    ):
        items = by_type.get(etype, [])
        if items:
            sections.append(
                {
                    "heading": heading,
                    "content": "; ".join(
                        str(i["data"].get("summary") or i.get("symbol") or i["evidence_id"]) for i in items[:10]
                    ),
                    "evidence_ids": [i["evidence_id"] for i in items[:10]],
                    "kind": "FACT",
                }
            )
    unresolved = by_type.get("UNRESOLVED_REFERENCE", [])
    limitations = list(packet.get("limitations", []))
    if unresolved:
        limitations.append(f"{len(unresolved)} reference(s) could not be resolved statically.")
    confidence = "HIGH" if sections else "INSUFFICIENT_EVIDENCE"
    return {
        "task_type": request.task_type.value,
        "summary": f"{target_name}: {len(direct)} direct relationship(s), {len(transitive)} transitive, "
        f"{len(unresolved)} unresolved reference(s).",
        "sections": sections,
        "limitations": limitations,
        "confidence": confidence,
        "suggested_followups": [],
    }
