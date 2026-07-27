from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from packages.chunking import CHUNKER_VERSION, build_chunk_text
from packages.core.config import Settings
from packages.embeddings import HashingEmbeddingProvider, build_embedding_provider, cosine, tokenize
from packages.ingestion.pipeline import ScanSummary, scan_local_repository
from packages.llm.interfaces import LLMConfigurationError, TaskType
from packages.llm.orchestration.query_service import QueryService
from packages.llm.providers.fake import FakeLLMProvider
from packages.retrieval.service import RETRIEVAL_STRATEGY_VERSION, RetrievalService
from packages.storage.models.analysis import CodeChunkRow, EmbeddingRow
from packages.storage.repositories.core import RevisionStore
from tests.conftest import FIXTURE_REPO


def test_tokenizer_splits_identifiers() -> None:
    assert tokenize("processPayment(Order order) fraud_service processing") == [
        "process",
        "payment",
        "order",
        "order",
        "fraud",
        "service",
        "process",
    ]


def test_hashing_embeddings_are_deterministic_and_semantic_lexically() -> None:
    p = HashingEmbeddingProvider(128)
    a, b = p.embed(["process payment for order", "payment processing of an order"])
    c = p.embed(["open database connection pool"])[0]
    assert p.embed(["process payment for order"])[0] == a
    assert cosine(a, b) > cosine(a, c)
    assert abs(sum(x * x for x in a) - 1.0) < 1e-3


@pytest.mark.parametrize("policy", ["DISABLED", "METADATA_ONLY"])
def test_remote_embeddings_require_source_opt_in(policy: str) -> None:
    settings = Settings(
        _env_file=None,
        embedding_provider="openai",
        embedding_model="test",
        llm_api_key="dummy",
        llm_source_policy=policy,
    )
    with pytest.raises(LLMConfigurationError, match="require LLM_SOURCE_POLICY=SOURCE_ALLOWED"):
        build_embedding_provider(settings)


def test_chunk_text_has_structure_metadata() -> None:
    text = build_chunk_text(
        file_path="a/B.java",
        package="a",
        parent="a.B",
        qualified_name="a.B.m(int)",
        kind="METHOD",
        signature="m(int)",
        dependencies=["a.C.x()"],
        source="void m(int x) {}",
    )
    assert text.startswith(
        "File: a/B.java\nPackage: a\nKind: METHOD\nSymbol: a.B.m(int)\nEnclosing: a.B\nSignature: m(int)\nDependencies: a.C.x()\nCode:\n"
    )


def test_scan_indexes_chunks_and_embeddings(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    assert (
        scanned_fixture.stats["chunks"] > 20 and scanned_fixture.stats["embeddings"] == scanned_fixture.stats["chunks"]
    )
    assert scanned_fixture.stats["embeddings_computed"] == scanned_fixture.stats["chunks"]
    with session_factory() as s:
        chunk = s.query(CodeChunkRow).filter(CodeChunkRow.revision_id == scanned_fixture.revision_id).first()
        assert chunk.chunker_version == CHUNKER_VERSION and "Dependencies:" in chunk.content or "Code:" in chunk.content
        emb = s.query(EmbeddingRow).filter(EmbeddingRow.code_chunk_id == chunk.id).one()
        assert emb.dimensions == 256 and len(emb.vector) == 256


def test_rescan_reuses_embeddings_by_content_hash(
    session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    first = scan_local_repository(FIXTURE_REPO, session_factory=session_factory, settings=test_settings)
    second = scan_local_repository(FIXTURE_REPO, session_factory=session_factory, settings=test_settings)
    assert first.stats["embeddings_computed"] > 0
    assert second.stats["embeddings_computed"] == 0 and second.stats["embeddings_reused"] == second.stats["chunks"]


def test_hybrid_search_finds_payment_processing(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    with session_factory() as s:
        revision = RevisionStore(s).get(scanned_fixture.revision_id)
        result = RetrievalService(s, test_settings).search(
            revision, "where is payment processing with fraud check handled?", limit=5
        )
    names = [h.qualified_name for h in result.hits]
    assert names[0].startswith("com.example.service.PaymentService.processPayment")
    top = result.hits[0]
    assert top.lexical_rank is not None and top.vector_rank is not None and top.score > 0
    assert "payment" in top.matched_terms
    assert result.expansions and all(e.expansion_relationship in {"CALLS", "CALLED_BY"} for e in result.expansions)
    assert result.strategy_version == RETRIEVAL_STRATEGY_VERSION


def test_lexical_search_ranks_candidates_beyond_old_cap(
    tmp_path: Path, session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    methods = "\n".join(f"void example{i}() {{ int payment = 1; }}" for i in range(410))
    (tmp_path / "Sample.java").write_text(f"class Sample {{\n{methods}\nvoid payment() {{}}\n}}", encoding="utf-8")
    scan = scan_local_repository(tmp_path, session_factory=session_factory, settings=test_settings)
    assert scan.error is None
    with session_factory() as s:
        rev = RevisionStore(s).get(scan.revision_id)
        [(hit, _, _)] = RetrievalService(s, test_settings).lexical(rev, "payment", limit=1)
    assert hit.qualified_name == "Sample.payment()"


def test_search_is_revision_scoped(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session], test_settings: Settings
) -> None:
    second = scan_local_repository(FIXTURE_REPO, session_factory=session_factory, settings=test_settings)
    with session_factory() as s:
        old = RevisionStore(s).get(scanned_fixture.revision_id)
        new = RevisionStore(s).get(second.revision_id)
        svc = RetrievalService(s, test_settings)
        from packages.storage.models.core import SymbolVersionRow

        for rev in (old, new):
            result = svc.search(rev, "order repository save", limit=5)
            assert result.hits
            for h in result.hits:
                assert s.get(SymbolVersionRow, h.symbol_version_id).revision_id == rev.id


def test_code_discovery_answer_is_grounded(
    scanned_fixture: ScanSummary, session_factory: sessionmaker[Session]
) -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url="sqlite+pysqlite:///:memory:",
        llm_enabled=True,
        llm_provider="fake",
    )
    with session_factory() as s:
        svc = QueryService(s, settings, FakeLLMProvider())
        answer = asyncio.run(
            svc.answer_question(scanned_fixture.repository_id, "Where is payment authorization implemented?")
        )
    assert answer.task_type is TaskType.CODE_DISCOVERY and answer.status == "COMPLETED"
    hits = [e for e in answer.packet.evidence if e.type.value == "RETRIEVAL_RESULT" and not e.data.get("expansion")]
    assert hits and hits[0].symbol.startswith("com.example.service.PaymentService")
    assert any(e.type.value == "SOURCE_SNIPPET" for e in answer.packet.evidence)
    assert answer.packet.retrieval_strategy_version == RETRIEVAL_STRATEGY_VERSION
    cited = {eid for sec in answer.output.sections for eid in sec.evidence_ids}
    assert cited <= answer.packet.evidence_ids()


def test_search_endpoint(client: TestClient, scanned_fixture: ScanSummary) -> None:
    r = client.post(
        f"/api/v1/repositories/{scanned_fixture.repository_id}/search",
        json={"query": "find orders for a customer", "limit": 3},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["revision_id"] == str(scanned_fixture.revision_id)
    assert any("findByCustomer" in h["qualified_name"] or "ordersFor" in h["qualified_name"] for h in body["hits"])
