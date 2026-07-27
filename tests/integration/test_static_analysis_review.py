from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from packages.core.config import Settings
from packages.ingestion.pipeline import ScanSummary
from packages.llm.interfaces import TaskType
from packages.llm.orchestration.query_service import QueryService
from packages.llm.providers.fake import FakeLLMProvider
from packages.static_analysis import cyclomatic_complexity
from packages.storage.models.analysis import FindingRow
from packages.storage.repositories.core import RevisionStore, SymbolStore

LLM = {"llm_enabled": True, "llm_provider": "fake"}


def test_cyclomatic_complexity_counts_decisions() -> None:
    src = """
    void f(int a, boolean b) {
        if (a > 1 && b) { } else if (a < 0) { }
        for (int i = 0; i < a; i++) { }
        while (b) { b = false; }
        int x = b ? 1 : 2;
        switch (a) { case 1: break; case 2: break; default: break; }
        try { } catch (Exception e) { }
    }
    """
    cc, empty = cyclomatic_complexity(src)
    # if(+1) &&(+1) else-if(+1) for(+1) while(+1) ternary(+1) case x2(+2) catch(+1) = 1 + 9
    assert cc == 10
    assert len(empty) == 1


def test_scan_persists_deterministic_findings(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    by_rule = scanned_fixture.stats["findings_by_rule"]
    assert by_rule["TOO_MANY_PARAMETERS"] == 1
    assert by_rule["HIGH_CYCLOMATIC_COMPLEXITY"] == 1
    assert by_rule["EMPTY_CATCH_BLOCK"] == 1
    assert by_rule["SYNTAX_ERROR"] == 1
    with session_factory() as s:
        rows = s.query(FindingRow).filter(FindingRow.revision_id == scanned_fixture.revision_id).all()
        assert all(r.source == "CUSTOM_RULE" and r.tool_name == "codegraph-java-rules" for r in rows)
        complexity = next(r for r in rows if r.rule_id == "HIGH_CYCLOMATIC_COMPLEXITY")
        assert complexity.file_path.endswith("LegacyReportService.java")
        assert complexity.evidence["cyclomatic_complexity"] > 10
        assert complexity.symbol_version_id is not None
        empty_catch = next(r for r in rows if r.rule_id == "EMPTY_CATCH_BLOCK")
        assert complexity.start_line < empty_catch.start_line <= complexity.end_line


def test_findings_endpoint_filters(
    client: TestClient, scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    repo = scanned_fixture.repository_id
    all_findings = client.get(f"/api/v1/repositories/{repo}/findings").json()
    assert all_findings["total"] >= 4
    errors = client.get(f"/api/v1/repositories/{repo}/findings", params={"severity": "ERROR"}).json()
    assert [f["rule_id"] for f in errors["items"]] == ["SYNTAX_ERROR"]
    with session_factory() as s:
        legacy = SymbolStore(s).find_by_qualified_name(
            scanned_fixture.revision_id, "com.example.report.LegacyReportService"
        )[0]
    scoped = client.get(f"/api/v1/repositories/{repo}/findings", params={"symbol_id": str(legacy.symbol_id)}).json()
    assert {f["rule_id"] for f in scoped["items"]} == {
        "TOO_MANY_PARAMETERS",
        "HIGH_CYCLOMATIC_COMPLEXITY",
        "EMPTY_CATCH_BLOCK",
    }


def test_ai_review_is_evidence_linked(scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]) -> None:
    settings = Settings(_env_file=None, app_env="test", database_url="sqlite+pysqlite:///:memory:", **LLM)
    with session_factory() as s:
        rev = RevisionStore(s).get(scanned_fixture.revision_id)
        target = SymbolStore(s).find_by_qualified_name(rev.id, "com.example.report.LegacyReportService")[0]
        svc = QueryService(s, settings, FakeLLMProvider())
        answer = asyncio.run(svc.review_symbol(scanned_fixture.repository_id, target.symbol_id))
    assert answer.task_type is TaskType.CODE_REVIEW and answer.status == "COMPLETED"
    types = {e.type.value for e in answer.packet.evidence}
    assert {"SYMBOL", "SOURCE_SNIPPET", "STATIC_FINDING", "DEPENDENCY_EDGE"} <= types
    out = answer.output
    assert out.findings and answer.validation.valid
    by_id = answer.packet.by_id()
    for f in out.findings:
        assert f.evidence_ids and all(e in by_id for e in f.evidence_ids)
        cited = by_id[f.evidence_ids[0]]
        assert cited.file_path == f.file_path and cited.start_line <= f.start_line <= f.end_line <= cited.end_line
        assert cited.type.value == "STATIC_FINDING" and f.hypothesis is True
    assert any("PMD/SpotBugs" in lim for lim in answer.packet.limitations)


def test_review_includes_related_tests(scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]) -> None:
    settings = Settings(_env_file=None, app_env="test", database_url="sqlite+pysqlite:///:memory:", **LLM)
    with session_factory() as s:
        rev = RevisionStore(s).get(scanned_fixture.revision_id)
        target = SymbolStore(s).find_by_qualified_name(
            rev.id, "com.example.service.PaymentService.processPayment(Order)"
        )[0]
        svc = QueryService(s, settings, FakeLLMProvider())
        answer = asyncio.run(svc.review_symbol(scanned_fixture.repository_id, target.symbol_id))
    tests = [e for e in answer.packet.evidence if e.type.value == "TEST_REFERENCE"]
    assert tests and tests[0].symbol.endswith("PaymentServiceTest.processPaymentRejectsFraud()")
    assert answer.output.confidence.value == "INSUFFICIENT_EVIDENCE"  # no analyzer findings on this method


def test_speculative_review_findings_are_rejected_or_flagged(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    settings = Settings(_env_file=None, app_env="test", database_url="sqlite+pysqlite:///:memory:", **LLM)
    speculative = {
        "task_type": "CODE_REVIEW",
        "summary": "s",
        "confidence": "HIGH",
        "limitations": [],
        "findings": [
            {
                "title": "SQL injection",
                "severity": "CRITICAL",
                "file_path": "src/main/java/com/example/service/PaymentService.java",
                "start_line": 1,
                "end_line": 2,
                "symbol": None,
                "evidence_ids": ["ev-fake"],
                "reasoning": "looks like it",
                "suggestion": None,
                "confidence": "HIGH",
                "hypothesis": False,
            },
        ],
    }
    with session_factory() as s:
        rev = RevisionStore(s).get(scanned_fixture.revision_id)
        target = SymbolStore(s).find_by_qualified_name(
            rev.id, "com.example.service.PaymentService.processPayment(Order)"
        )[0]
        svc = QueryService(s, settings, FakeLLMProvider(scripted=[speculative]))
        answer = asyncio.run(svc.review_symbol(scanned_fixture.repository_id, target.symbol_id))
    assert answer.output.findings == []
    assert answer.validation.rejected_findings == ["SQL injection"] and not answer.validation.valid


def test_review_endpoint(
    client: TestClient, scanned_fixture: ScanSummary, session_factory: sessionmaker[Session], monkeypatch
) -> None:
    from packages.core.config import get_settings

    monkeypatch.setenv("LLM_ENABLED", "true")
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    get_settings.cache_clear()
    with session_factory() as s:
        target = SymbolStore(s).find_by_qualified_name(
            scanned_fixture.revision_id, "com.example.report.LegacyReportService"
        )[0]
    r = client.post(f"/api/v1/repositories/{scanned_fixture.repository_id}/symbols/{target.symbol_id}/reviews", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["task_type"] == "CODE_REVIEW" and body["answer"]["findings"]
    assert all(f["evidence_ids"] for f in body["answer"]["findings"])
    q = client.post(
        f"/api/v1/repositories/{scanned_fixture.repository_id}/questions",
        json={"question": "Review this class for risks", "target_symbol_id": str(target.symbol_id)},
    )
    assert q.json()["task_type"] == "CODE_REVIEW"
