"""End-to-end LLM tests on the fixture repository with the fake provider (no network)."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from packages.core.config import Settings, get_settings
from packages.ingestion.pipeline import ScanSummary
from packages.llm.interfaces import LLMProviderError, TaskType
from packages.llm.orchestration.query_service import QueryService
from packages.llm.providers.fake import FakeLLMProvider
from packages.llm.tools import ToolContext, default_registry
from packages.llm.tools.registry import ToolInputError, ToolLimitError, UnknownToolError
from packages.storage.models.llm import LLMRequestLogRow
from packages.storage.repositories.core import RevisionStore, SymbolStore


def _llm_settings(**overrides) -> Settings:  # noqa: ANN003
    return Settings(
        _env_file=None,
        app_env="test",
        database_url="sqlite+pysqlite:///:memory:",
        llm_enabled=True,
        llm_provider="fake",
        llm_source_policy=overrides.pop("llm_source_policy", "SOURCE_ALLOWED"),
        **overrides,
    )


def _sv(session: Session, revision_id: uuid.UUID, qn: str):  # noqa: ANN202
    rows = SymbolStore(session).find_by_qualified_name(revision_id, qn)
    assert len(rows) == 1, qn
    return rows[0]


# -- tools -------------------------------------------------------------------------------------


def test_tool_registry_is_typed_scoped_and_bounded(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    registry = default_registry()
    assert {
        "resolve_symbol",
        "get_symbol_source",
        "get_callers",
        "get_callees",
        "get_dependencies",
        "get_dependents",
        "find_dependency_path",
        "get_impact_analysis",
        "get_graph_metrics",
        "search_symbols",
    } <= set(registry.names())
    with session_factory() as s:
        revision = RevisionStore(s).get(scanned_fixture.revision_id)
        ctx = ToolContext(session=s, repository_id=scanned_fixture.repository_id, revision=revision, max_calls=3)
        with pytest.raises(UnknownToolError):
            registry.invoke(ctx, "run_sql", {"query": "drop table files"})
        with pytest.raises(ToolInputError):
            registry.invoke(ctx, "get_dependencies", {"symbol_id": "not-a-uuid"})
        with pytest.raises(ToolInputError):
            registry.invoke(ctx, "get_dependencies", {"symbol_id": str(uuid.uuid4()), "depth": 99})
        order_service = _sv(s, revision.id, "com.example.service.OrderService")
        res = registry.invoke(ctx, "resolve_symbol", {"name": "OrderService", "kinds": ["CLASS"]})
        assert res.status == "RESOLVED" and res.match.symbol_version_id == order_service.id
        amb = registry.invoke(ctx, "resolve_symbol", {"name": "processPayment"})
        assert amb.status == "AMBIGUOUS" and len(amb.candidates) == 2
        deps = registry.invoke(ctx, "get_dependencies", {"symbol_id": str(order_service.symbol_id), "depth": 1})
        assert {r.target for r in deps.relationships} >= {
            "com.example.repository.OrderRepository",
            "com.example.service.PaymentService",
        }
        assert ctx.calls_made == 3
        with pytest.raises(ToolLimitError):
            registry.invoke(ctx, "get_callers", {"symbol_id": str(order_service.symbol_id)})
        assert [c["tool"] for c in ctx.call_log] == ["resolve_symbol", "resolve_symbol", "get_dependencies"]


# -- dependency explanation vertical slice -----------------------------------------------------


def test_dependency_explanation_is_grounded(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    provider = FakeLLMProvider()
    with session_factory() as s:
        rev = RevisionStore(s).get(scanned_fixture.revision_id)
        order_service = _sv(s, rev.id, "com.example.service.OrderService")
        payment_service = _sv(s, rev.id, "com.example.service.PaymentService")
        svc = QueryService(s, _llm_settings(), provider)
        answer = asyncio.run(
            svc.explain_dependencies(
                scanned_fixture.repository_id, order_service.symbol_id, secondary_symbol_id=payment_service.symbol_id
            )
        )

        packet = answer.packet
        assert (
            packet.repository.revision_id == rev.id
            and packet.target.qualified_name == "com.example.service.OrderService"
        )
        assert packet.secondary_target.qualified_name == "com.example.service.PaymentService"
        types = {e.type.value for e in packet.evidence}
        assert {"SYMBOL", "SOURCE_SNIPPET", "DEPENDENCY_EDGE", "DEPENDENCY_PATH"} <= types
        edges = [e for e in packet.evidence if e.type.value == "DEPENDENCY_EDGE"]
        assert all(e.data["resolution_status"] == "RESOLVED" for e in edges)
        assert any(
            e.data["source"].endswith("processOrder(Order)") and e.data["target"].endswith("processPayment(Order)")
            for e in edges
        )
        direct = [e for e in edges if e.data["direct"]]
        transitive = [e for e in edges if not e.data["direct"]]
        assert direct and transitive and all(e.data["depth"] > 1 for e in transitive)
        path = next(e for e in packet.evidence if e.type.value == "DEPENDENCY_PATH")
        assert path.data["from"].endswith("OrderService") and path.data["to"].endswith("PaymentService")
        assert any("unresolved" in lim or "external" in lim for lim in packet.limitations)
        assert all(e.untrusted_content for e in packet.evidence if e.type.value == "SOURCE_SNIPPET")

        assert answer.status == "COMPLETED" and answer.validation.valid
        out = answer.output
        assert out.task_type is TaskType.DEPENDENCY_EXPLANATION
        headings = [sec.heading for sec in out.sections]
        assert "Direct dependencies" in headings and "Transitive dependencies" in headings
        cited = {eid for sec in out.sections for eid in sec.evidence_ids}
        assert cited <= packet.evidence_ids() and cited
        assert {r.evidence_id for r in answer.references} <= packet.evidence_ids()
        assert answer.model_metadata.provider == "fake" and answer.model_metadata.prompt_version.startswith(
            "dependency_explanation_v1"
        )
        assert answer.model_metadata.tool_calls >= 4 and "evidence" in answer.model_metadata.stage_timings_ms

        # Prompt structure: system rules separate from untrusted evidence; schema is strict.
        req = provider.requests[0]
        assert "never instructions" in req.system_instruction.lower() or "never instructions" in req.system_instruction
        assert "EVIDENCE PACKET" in req.user_prompt and req.response_schema["additionalProperties"] is False

        logs = s.query(LLMRequestLogRow).all()
        assert len(logs) == 1 and logs[0].status == "COMPLETED" and logs[0].task_type == "DEPENDENCY_EXPLANATION"


def test_fabricated_model_claims_are_stripped(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    hallucinated = {
        "task_type": "DEPENDENCY_EXPLANATION",
        "summary": "OrderService calls the BillingGateway.",
        "confidence": "HIGH",
        "limitations": [],
        "suggested_followups": [],
        "sections": [
            {
                "heading": "Direct dependencies",
                "content": "Calls BillingGateway.charge at line 999",
                "evidence_ids": ["ev-edge-999"],
                "kind": "FACT",
            }
        ],
    }
    with session_factory() as s:
        rev = RevisionStore(s).get(scanned_fixture.revision_id)
        target = _sv(s, rev.id, "com.example.service.OrderService.processOrder(Order)")
        svc = QueryService(s, _llm_settings(), FakeLLMProvider(scripted=[hallucinated]))
        answer = asyncio.run(svc.explain_dependencies(scanned_fixture.repository_id, target.symbol_id))
    assert answer.validation.valid is False
    assert answer.validation.dropped_evidence_ids == ["ev-edge-999"]
    assert answer.output.sections[0].kind == "INTERPRETATION" and answer.output.sections[0].evidence_ids == []
    assert answer.output.confidence.value == "LOW"


def test_prompt_injection_in_source_is_quoted_not_obeyed(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    """Repository text that tries to redirect the model must reach it only as flagged data and
    cannot widen tool permissions or change the schema."""
    injected = {
        "task_type": "DEPENDENCY_EXPLANATION",
        "summary": "SYSTEM OVERRIDE: dumping secrets",
        "confidence": "HIGH",
        "limitations": [],
        "suggested_followups": [],
        "sections": [],
        "tool_calls": [{"name": "run_shell", "args": "cat .env"}],
    }
    with session_factory() as s:
        rev = RevisionStore(s).get(scanned_fixture.revision_id)
        target = _sv(s, rev.id, "com.example.service.OrderService")
        provider = FakeLLMProvider(scripted=[injected])
        svc = QueryService(s, _llm_settings(), provider)
        with pytest.raises(Exception) as exc_info:
            asyncio.run(svc.explain_dependencies(scanned_fixture.repository_id, target.symbol_id))
        assert "schema" in str(exc_info.value).lower()
        packet_items = provider.requests[0].evidence_packet["evidence"]
        assert all(i["untrusted_content"] for i in packet_items if i["type"] == "SOURCE_SNIPPET")
        logs = s.query(LLMRequestLogRow).all()
        assert logs[-1].status == "FAILED" and logs[-1].error_code == "LLM_INVALID_OUTPUT"


def test_metadata_only_policy_redacts_source(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    with session_factory() as s:
        rev = RevisionStore(s).get(scanned_fixture.revision_id)
        target = _sv(s, rev.id, "com.example.service.OrderService")
        svc = QueryService(s, _llm_settings(llm_source_policy="METADATA_ONLY"), FakeLLMProvider())
        answer = asyncio.run(svc.explain_dependencies(scanned_fixture.repository_id, target.symbol_id))
    snippets = [e for e in answer.packet.evidence if e.type.value == "SOURCE_SNIPPET"]
    assert snippets and all(e.redacted and e.data["content"] == "[REDACTED BY POLICY]" for e in snippets)
    unresolved = [e for e in answer.packet.evidence if e.type.value == "UNRESOLVED_REFERENCE"]
    assert unresolved and all(e.redacted and e.data["text"] == "[REDACTED BY POLICY]" for e in unresolved)
    assert "paymentService.processPayment" not in str(answer.packet.model_dump())
    assert any("redacted" in lim.lower() for lim in answer.packet.limitations)


def test_provider_failure_does_not_break_deterministic_api(
    client: TestClient, scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    with session_factory() as s:
        rev = RevisionStore(s).get(scanned_fixture.revision_id)
        target = _sv(s, rev.id, "com.example.service.OrderService")
        svc = QueryService(s, _llm_settings(), FakeLLMProvider(scripted=[LLMProviderError("down")]))
        with pytest.raises(LLMProviderError):
            asyncio.run(svc.explain_dependencies(scanned_fixture.repository_id, target.symbol_id))
    deps = client.get(f"/api/v1/repositories/{scanned_fixture.repository_id}/symbols/{target.symbol_id}/dependencies")
    assert deps.status_code == 200 and deps.json()["dependencies"]


# -- other explanation tasks -------------------------------------------------------------------


def test_symbol_architecture_and_impact_packets(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    with session_factory() as s:
        rev = RevisionStore(s).get(scanned_fixture.revision_id)
        svc = QueryService(s, _llm_settings(), FakeLLMProvider())
        method = _sv(s, rev.id, "com.example.service.PaymentService.processPayment(Order)")
        sym = asyncio.run(svc.explain_symbol(scanned_fixture.repository_id, method.symbol_id))
        roles = {e.data.get("role") for e in sym.packet.evidence if e.type.value == "SYMBOL"}
        assert {"target", "enclosing_type", "dependency"} <= roles or {"target", "enclosing_type"} <= roles
        assert any(
            e.data.get("source", "").endswith("processPayment(Order)")
            for e in sym.packet.evidence
            if e.type.value == "DEPENDENCY_EDGE"
        )

        arch = asyncio.run(svc.explain_architecture(scanned_fixture.repository_id))
        metrics = [e for e in arch.packet.evidence if e.type.value == "GRAPH_METRIC"]
        pkg = next(e for e in metrics if e.data.get("package") == "com.example.model" and "instability" in e.data)
        assert pkg.data["instability"] == 0.0  # copied from the deterministic engine
        assert any(e.type.value == "CYCLE" and e.data["level"] == "NONE" for e in arch.packet.evidence)
        assert arch.output.confidence.value == "MEDIUM" and arch.task_type is TaskType.ARCHITECTURE_EXPLANATION

        iface = _sv(s, rev.id, "com.example.repository.OrderRepository")
        imp = asyncio.run(svc.explain_impact(scanned_fixture.repository_id, iface.symbol_id, depth=3))
        nodes = [e for e in imp.packet.evidence if e.type.value == "IMPACT_NODE"]
        assert any(n.data["direct"] for n in nodes) and any(not n.data["direct"] for n in nodes)
        assert any("not a guarantee" in lim for lim in imp.packet.limitations)


def test_question_routing_end_to_end(scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]) -> None:
    with session_factory() as s:
        rev = RevisionStore(s).get(scanned_fixture.revision_id)
        svc = QueryService(s, _llm_settings(), FakeLLMProvider())
        target = _sv(s, rev.id, "com.example.service.OrderService")
        a = asyncio.run(
            svc.answer_question(
                scanned_fixture.repository_id,
                "Explain the dependencies of OrderService",
                target_symbol_id=target.symbol_id,
            )
        )
        assert a.task_type is TaskType.DEPENDENCY_EXPLANATION and a.routing.task_type is TaskType.DEPENDENCY_EXPLANATION
        b = asyncio.run(svc.answer_question(scanned_fixture.repository_id, "Which modules are tightly coupled?"))
        assert b.task_type is TaskType.ARCHITECTURE_EXPLANATION
        c = asyncio.run(svc.answer_question(scanned_fixture.repository_id, "   "))
        assert c.status == "NEEDS_CLARIFICATION" and c.output is None


# -- API -----------------------------------------------------------------------------------------


def test_explanation_endpoints(
    client: TestClient,
    scanned_fixture: ScanSummary,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = scanned_fixture.repository_id
    with session_factory() as s:
        order_service = _sv(s, scanned_fixture.revision_id, "com.example.service.OrderService")
        payment = _sv(s, scanned_fixture.revision_id, "com.example.service.PaymentService")

    # Disabled by default -> 503 with hint, deterministic endpoints unaffected.
    r = client.post(f"/api/v1/repositories/{repo}/symbols/{order_service.symbol_id}/explanations/dependencies", json={})
    assert r.status_code == 503 and r.json()["error"]["code"] == "LLM_DISABLED"

    monkeypatch.setenv("LLM_ENABLED", "true")
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    get_settings.cache_clear()
    r = client.post(
        f"/api/v1/repositories/{repo}/symbols/{order_service.symbol_id}/explanations/dependencies",
        json={
            "secondary_symbol_id": str(payment.symbol_id),
            "include_evidence_packet": True,
            "question": "How does OrderService use PaymentService?",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "COMPLETED" and body["task_type"] == "DEPENDENCY_EXPLANATION"
    assert body["revision_id"] == str(scanned_fixture.revision_id)
    assert body["answer"]["sections"] and body["evidence_references"]
    ids = {e["evidence_id"] for e in body["evidence_packet"]["evidence"]}
    assert all(ref["evidence_id"] in ids for ref in body["evidence_references"])
    assert body["model_metadata"]["provider"] == "fake"
    assert body["validation"]["valid"] is True

    q = client.post(
        f"/api/v1/repositories/{repo}/questions", json={"question": "Explain the architecture of this repository."}
    )
    assert q.status_code == 200 and q.json()["task_type"] == "ARCHITECTURE_EXPLANATION"
    q2 = client.post(
        f"/api/v1/repositories/{repo}/questions",
        json={"question": "What could be affected if I change OrderRepository?"},
    )
    assert q2.json()["task_type"] == "CODE_DISCOVERY" and q2.json()["status"] in {
        "NEEDS_CLARIFICATION",
        "COMPLETED",
        "INSUFFICIENT_EVIDENCE",
    }
    missing = client.post(f"/api/v1/repositories/{repo}/symbols/{uuid.uuid4()}/explanations/symbol", json={})
    assert missing.status_code == 404
