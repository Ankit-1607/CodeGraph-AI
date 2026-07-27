from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from packages.ingestion.pipeline import ScanSummary
from tests.conftest import FIXTURE_REPO


def _symbol(client: TestClient, repo_id: uuid.UUID, qualified_name: str) -> dict:
    name = qualified_name.rsplit(".", 1)[-1].split("(")[0]
    page = client.get(f"/api/v1/repositories/{repo_id}/symbols", params={"q": name, "limit": 100}).json()
    matches = [s for s in page["items"] if s["qualified_name"] == qualified_name]
    assert len(matches) == 1, (qualified_name, [s["qualified_name"] for s in page["items"]])
    return matches[0]


def test_repository_and_revision_listing(client: TestClient, scanned_fixture: ScanSummary) -> None:
    repo = client.get(f"/api/v1/repositories/{scanned_fixture.repository_id}").json()
    assert repo["active_revision_id"] == str(scanned_fixture.revision_id)
    revisions = client.get(f"/api/v1/repositories/{scanned_fixture.repository_id}/revisions").json()
    assert revisions[0]["state"] == "ACTIVE"
    run = client.get(f"/api/v1/analysis-runs/{scanned_fixture.analysis_run_id}").json()
    assert run["status"] == "SUCCEEDED" and run["stats"]["edges"] > 0


def test_unknown_repository_returns_404(client: TestClient) -> None:
    response = client.get(f"/api/v1/repositories/{uuid.uuid4()}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "REPOSITORY_NOT_FOUND"


def test_symbol_search_filters(client: TestClient, scanned_fixture: ScanSummary) -> None:
    repo_id = scanned_fixture.repository_id
    page = client.get(f"/api/v1/repositories/{repo_id}/symbols", params={"kind": "INTERFACE"}).json()
    assert [s["qualified_name"] for s in page["items"]] == ["com.example.repository.OrderRepository"]
    page = client.get(f"/api/v1/repositories/{repo_id}/symbols", params={"q": "process", "kind": "METHOD"}).json()
    assert page["total"] == 4
    assert all("process" in s["name"].lower() for s in page["items"])
    page = client.get(
        f"/api/v1/repositories/{repo_id}/symbols",
        params={"file_path": "src/main/java/com/example/model/Order.java"},
    ).json()
    assert {s["kind"] for s in page["items"]} == {"CLASS", "FIELD", "CONSTRUCTOR", "METHOD"}


def test_dependency_endpoint_is_revision_scoped_and_directional(
    client: TestClient, scanned_fixture: ScanSummary
) -> None:
    repo_id = scanned_fixture.repository_id
    process_order = _symbol(client, repo_id, "com.example.service.OrderService.processOrder(Order)")
    body = client.get(f"/api/v1/repositories/{repo_id}/symbols/{process_order['symbol_id']}/dependencies").json()
    assert body["revision_id"] == str(scanned_fixture.revision_id)
    callers = {r["source"]["qualified_name"] for r in body["callers"]}
    callees = {r["target"]["qualified_name"] for r in body["callees"]}
    assert callers == {"com.example.controller.OrderController.submit(String,double,String)"}
    assert {
        "com.example.service.PaymentService.processPayment(Order)",
        "com.example.repository.OrderRepository.save(Order)",
    } <= callees
    for r in body["callees"]:
        assert r["source"]["qualified_name"] == process_order["qualified_name"]
        assert r["site_file_path"].endswith("OrderService.java") and r["site_start_line"] >= 20
    assert body["reference_status_counts"]["EXTERNAL"] >= 1  # LOGGER.info(...) is java.util.logging
    assert body["reference_status_counts"]["RESOLVED"] >= 4
    assert body["edge_policy"]["callers_callees"] == ["CALLS"]

    # Explicit unknown revision must fail, not fall back to active.
    r = client.get(
        f"/api/v1/repositories/{repo_id}/symbols/{process_order['symbol_id']}/dependencies",
        params={"revision_id": str(uuid.uuid4())},
    )
    assert r.status_code == 404 and r.json()["error"]["code"] == "REVISION_NOT_FOUND"


def test_symbol_source_and_path(client: TestClient, scanned_fixture: ScanSummary) -> None:
    repo_id = scanned_fixture.repository_id
    controller = _symbol(client, repo_id, "com.example.controller.OrderController.submit(String,double,String)")
    repo_iface = _symbol(client, repo_id, "com.example.repository.OrderRepository")
    src = client.get(f"/api/v1/repositories/{repo_id}/symbols/{controller['symbol_id']}/source").json()
    assert src["content"].lstrip().startswith("public String submit(")
    assert src["start_line"] == controller["start_line"]
    path = client.get(
        f"/api/v1/repositories/{repo_id}/symbols/{controller['symbol_id']}/path", params={"to": repo_iface["symbol_id"]}
    ).json()
    assert path["found"] is True
    chain = [path["path"][0]["source"]["qualified_name"]] + [p["target"]["qualified_name"] for p in path["path"]]
    assert chain[0] == controller["qualified_name"]
    assert chain[-1].startswith("com.example.repository.OrderRepository")


def test_impact_distinguishes_direct_and_transitive(client: TestClient, scanned_fixture: ScanSummary) -> None:
    repo_id = scanned_fixture.repository_id
    repo_iface = _symbol(client, repo_id, "com.example.repository.OrderRepository")
    body = client.get(
        f"/api/v1/repositories/{repo_id}/symbols/{repo_iface['symbol_id']}/impact", params={"depth": 3}
    ).json()
    direct = {n["symbol"]["qualified_name"] for n in body["direct"]}
    transitive = {n["symbol"]["qualified_name"] for n in body["transitive"]}
    assert "com.example.service.OrderService.processOrder(Order)" in direct  # calls save(Order)
    assert "com.example.repository.InMemoryOrderRepository" in direct  # IMPLEMENTS
    assert "com.example.controller.OrderController.submit(String,double,String)" in transitive
    assert not (direct & transitive)
    assert "not a guarantee" in body["disclaimer"]


def test_architecture_metrics(client: TestClient, scanned_fixture: ScanSummary) -> None:
    repo_id = scanned_fixture.repository_id
    body = client.get(f"/api/v1/repositories/{repo_id}/architecture").json()
    assert body["type_count"] == 10
    by_name = {t["qualified_name"]: t for t in body["types"]}
    assert by_name["com.example.model.Order"]["fan_in"] >= 4
    assert by_name["com.example.model.Order"]["fan_out"] == 0
    pkgs = {p["package"]: p for p in body["packages"]}
    assert pkgs["com.example.model"]["instability"] == 0.0  # only depended upon
    assert pkgs["com.example.controller"]["instability"] == 1.0  # only depends on others
    assert body["definitions"]["instability"].startswith("I = Ce / (Ca + Ce)")
    assert client.get(f"/api/v1/repositories/{repo_id}/cycles").json() == []


def test_register_local_repository_requires_flag(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    r = client.post("/api/v1/repositories", json={"local_path": str(FIXTURE_REPO)})
    assert r.status_code == 400 and "disabled" in r.json()["error"]["message"]


def test_register_remote_repository_validates_url(client: TestClient) -> None:
    assert client.post("/api/v1/repositories", json={"url": "git://example.com/x.git"}).status_code == 400
    assert client.post("/api/v1/repositories", json={"url": "https://user:pw@example.com/x.git"}).status_code == 400
    assert client.post("/api/v1/repositories", json={"url": "https://localhost/x.git"}).status_code == 400
    ok = client.post("/api/v1/repositories", json={"url": "https://example.com/org/project.git", "branch": "main"})
    assert ok.status_code == 201 and ok.json()["name"] == "project"


def test_scan_via_api_runs_in_background(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from packages.core.config import get_settings

    monkeypatch.setenv("ALLOW_LOCAL_REPOSITORY_PATHS", "true")
    get_settings.cache_clear()
    created = client.post("/api/v1/repositories", json={"local_path": str(FIXTURE_REPO)}).json()
    queued = client.post(f"/api/v1/repositories/{created['repository_id']}/scans")
    assert queued.status_code == 202 and queued.json()["status"] == "QUEUED"
    # TestClient runs background tasks before returning; the run is now complete.
    run = client.get(f"/api/v1/analysis-runs/{queued.json()['analysis_run_id']}").json()
    assert run["status"] == "SUCCEEDED", run
    repo = client.get(f"/api/v1/repositories/{created['repository_id']}").json()
    assert repo["active_revision_id"] == run["revision_id"]
    assert run["started_at"] is not None
    runs = client.get(f"/api/v1/repositories/{created['repository_id']}/analysis-runs").json()
    assert [item["analysis_run_id"] for item in runs] == [queued.json()["analysis_run_id"]]

    revisions = client.get(f"/api/v1/repositories/{created['repository_id']}/revisions").json()
    assert revisions[0]["analysis_run_id"] == queued.json()["analysis_run_id"]


def test_scan_keeps_failed_preparation_on_the_queued_run(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from packages.core.exceptions import IngestionError

    def fail_remote(*args):
        raise IngestionError("remote fetch failed")

    monkeypatch.setattr("packages.ingestion.service._materialize_remote", fail_remote)
    repo = client.post("/api/v1/repositories", json={"url": "https://example.com/org/project.git"}).json()
    queued = client.post(f"/api/v1/repositories/{repo['repository_id']}/scans")
    assert queued.status_code == 202
    run = client.get(f"/api/v1/analysis-runs/{queued.json()['analysis_run_id']}").json()
    assert run["status"] == "FAILED" and run["started_at"] is not None
    assert run["revision_id"] is None and run["error_message"] == "DISCOVERY: remote fetch failed"
