from fastapi.testclient import TestClient

from packages.core.config import get_settings
from packages.ingestion.pipeline import ScanSummary


def test_explorer_shell_and_assets_keep_existing_api_auth(client: TestClient, monkeypatch) -> None:
    monkeypatch.setenv("API_KEYS", "test-key")
    get_settings.cache_clear()
    page = client.get("/")
    assert page.status_code == 200
    assert "Java repository explorer" in page.text
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    for asset in ("/explorer-assets/explorer.js", "/explorer-assets/styles.css"):
        assert asset in page.text
        assert client.get(asset).status_code == 200
    assert "test-key" not in page.text
    assert client.get("/api/v1/repositories").status_code == 401
    assert client.get("/api/v1/repositories", headers={"X-API-Key": "test-key"}).status_code == 200
    assert client.get("/docs").status_code == 200


def test_explorer_fixture_workflow_api_contract(client: TestClient, scanned_fixture: ScanSummary) -> None:
    repositories = client.get("/api/v1/repositories").json()
    repo = next(row for row in repositories if row["name"] == scanned_fixture.repository_name)
    assert repo["active_revision_id"] == str(scanned_fixture.revision_id)
    url = f"/api/v1/repositories/{repo['repository_id']}"
    revision = {"revision_id": repo["active_revision_id"]}
    symbols = client.get(f"{url}/symbols", params={**revision, "q": "processPayment", "kind": "METHOD"}).json()
    payment, overload = (
        next(item for item in symbols["items"] if item["qualified_name"].endswith(signature))
        for signature in ("PaymentService.processPayment(Order)", "PaymentService.processPayment(Order,String)")
    )
    assert payment["symbol_id"] != overload["symbol_id"]
    method = f"{url}/symbols/{payment['symbol_id']}"
    assert "processPayment" in client.get(f"{method}/source", params=revision).json()["content"]
    body = client.get(f"{method}/dependencies", params=revision).json()
    caller = next(edge for edge in body["callers"] if "OrderService.processOrder(" in edge["source"]["qualified_name"])
    assert caller["target"]["symbol_id"] == payment["symbol_id"]
    assert caller["site_start_line"] > 0
    related = client.get(f"{url}/symbols/{caller['source']['symbol_id']}", params=revision).json()
    assert related["qualified_name"] == caller["source"]["qualified_name"]
    impact = client.get(f"{method}/impact", params={**revision, "depth": 3, "limit": 50}).json()
    assert any(item["symbol"]["symbol_id"] == related["symbol_id"] for item in impact["direct"])
    search = client.post(f"{url}/search", json={**revision, "query": "process an order payment", "expand_graph": False})
    assert search.status_code == 200 and search.json()["hits"]
