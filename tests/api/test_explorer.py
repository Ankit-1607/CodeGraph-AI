import subprocess
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from packages.core.config import get_settings
from packages.core.enums import AnalysisStage
from packages.ingestion.pipeline import ScanSummary, scan_local_repository
from packages.ingestion.progress import ScanProgress
from packages.llm.providers.fake import FakeLLMProvider

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "fixture-java-project"
BASE = "/api/v1/repositories"
PACKAGES = "src/main/java/com/example"


@pytest.mark.parametrize(
    ("filename", "declaration"),
    [
        ("Example.java", "class Example {\n    int value = 1;\n}\n"),
        ("example.py", "def example():\n    value = 1\n    return value\n"),
        ("example.c", "int example(void) {\n    int value = 1;\n    return value;\n}\n"),
        ("example.cpp", "int example() {\n    auto value = 1;\n    return value;\n}\n"),
        ("example.js", "export function example() {\n    const value = 1;\n    return value;\n}\n"),
        ("example.ts", "export function example(): number {\n    const value = 1;\n    return value;\n}\n"),
    ],
)
def test_apply_reviewed_diff_requires_approval_and_preserves_index(
    client: TestClient, session_factory, test_settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    filename: str, declaration: str,
) -> None:
    source = tmp_path / filename
    original = declaration.encode()
    source.write_bytes(original)

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True).stdout

    git("init")
    git("add", filename)
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "Fixture")
    head = git("rev-parse", "HEAD")
    scan = scan_local_repository(tmp_path, session_factory=session_factory, settings=test_settings)
    assert scan.status == "SUCCEEDED", scan.error
    url = f"{BASE}/{scan.repository_id}/patches/apply"
    lines = declaration.splitlines(keepends=True)
    diff = f"--- a/{filename}\n+++ b/{filename}\n@@ -1,{len(lines)} +1,{len(lines)} @@\n"
    diff += " " + lines[0] + "-" + lines[1] + "+" + lines[1].replace("value = 1", "value = 7")
    diff += "".join(" " + line for line in lines[2:])
    body = {"revision_id": str(scan.revision_id), "diff": diff, "approved": True}
    with TestClient(client.app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)) as local:
        headers = {"Origin": "http://127.0.0.1:8000"}
        assert local.post(url, json=body, headers=headers).status_code == 403
        monkeypatch.setenv("APP_ENV", "development")
        monkeypatch.setenv("ALLOW_LOCAL_REPOSITORY_PATHS", "true")
        monkeypatch.setenv("ALLOW_LOCAL_PATCH_APPLY", "true")
        get_settings.cache_clear()
        assert local.post(url, json=body).status_code == 403
        assert local.post(url, json={**body, "approved": False}, headers=headers).status_code == 422
        bad = local.post(url, json={**body, "diff": diff.replace(filename, f"../{filename}")}, headers=headers)
        assert bad.status_code == 400
        source.write_bytes(original + b"// local edit\n")
        dirty = local.post(url, json=body, headers=headers)
        assert dirty.status_code == 400 and "dirty" in dirty.json()["error"]["message"]
        source.write_bytes(original)
        applied = local.post(url, json=body, headers=headers)
        assert applied.status_code == 200, applied.text
        assert applied.json() == {"changed_files": [filename]}
        assert source.read_bytes().replace(b"\r\n", b"\n") == original.replace(b"value = 1", b"value = 7")
        assert git("rev-parse", "HEAD") == head
        assert git("diff", "--cached", "--name-only") == ""
        assert local.get(f"{BASE}/{scan.repository_id}").json()["active_revision_id"] == str(scan.revision_id)


def test_investigation_pdf_is_local_text_preview(client: TestClient) -> None:
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 20 150 Td (PaymentService refund report) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): DictionaryObject({
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }),
        }),
    })
    pdf = BytesIO()
    writer.write(pdf)
    headers = {"Content-Type": "application/pdf"}
    url = "/api/v1/investigation-pdf"
    assert client.post(url, content=pdf.getvalue(), headers=headers).json() == {
        "text": "PaymentService refund report", "truncated": False,
    }
    assert client.post(url, content=b"not a PDF", headers=headers).status_code == 422
    assert client.post(url, content=b"x" * (2 * 1024 * 1024 + 1), headers=headers).status_code == 413


def test_investigation_asks_for_missing_details_without_calling_provider(
    client: TestClient, scanned_fixture: ScanSummary, monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = FakeLLMProvider()
    monkeypatch.setattr("apps.api.routes.reasoning.build_provider", lambda _: provider)
    response = client.post(f"{BASE}/{scanned_fixture.repository_id}/investigations", json={
        "kind": "bug", "revision_id": str(scanned_fixture.revision_id), "share_report": True,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "NEEDS_CLARIFICATION"
    assert "actual behavior" in body["clarification"]["hint"] and not provider.requests


@pytest.mark.parametrize("source_policy", ["SOURCE_ALLOWED", "METADATA_ONLY"])
def test_investigation_builds_only_snapshot_anchored_diffs(
    client: TestClient, scanned_fixture: ScanSummary, monkeypatch: pytest.MonkeyPatch, source_policy: str,
) -> None:
    monkeypatch.setenv("LLM_SOURCE_POLICY", source_policy)
    get_settings.cache_clear()
    url = f"{BASE}/{scanned_fixture.repository_id}"
    revision = str(scanned_fixture.revision_id)
    payment, = client.get(f"{url}/symbols", params={"q": "PaymentService.processPayment(Order)"}).json()["items"]
    before = "        return charge(order.getAmount());"

    def generate(request):
        source = next(item for item in request.evidence_packet["evidence"] if item["type"] == "SOURCE_SNIPPET")
        assert source["redacted"] == (source_policy == "METADATA_ONLY")
        assert "PDF report about rejects" in request.user_prompt
        revising = "Keep my manual null guard" in request.user_prompt
        if revising:
            assert "+        if (order == null) return false;" in request.user_prompt
        return {
            "task_type": "INVESTIGATION", "summary": "Investigate zero-value payment.",
            "sections": [{
                "heading": "Hypothesis", "content": "The payment path may need a guard.",
                "evidence_ids": [source["evidence_id"]], "kind": "INTERPRETATION",
            }],
            "limitations": [], "confidence": "MEDIUM", "suggested_followups": ["Test a zero-value order."],
            "edits": [
                {"evidence_id": source["evidence_id"], "before": "not an indexed line", "after": "unverified"},
                {
                    "evidence_id": source["evidence_id"], "before": before,
                    "after": "        if (order == null) return false;\n" + before if revising else "        return false;",
                },
            ],
        }

    provider = FakeLLMProvider(generator=generate)
    monkeypatch.setattr("apps.api.routes.reasoning.build_provider", lambda _: provider)
    payload = {
        "kind": "feature", "revision_id": revision, "target_symbol_id": payment["symbol_id"],
        "expected": "Reject zero-value payments consistently.", "pdf_text": "PDF report about rejects",
    }
    assert client.post(f"{url}/investigations", json=payload).status_code == 422
    assert not provider.requests
    response = client.post(f"{url}/investigations", json={**payload, "share_report": True})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "COMPLETED" and body["revision_id"] == revision
    assert body["evidence_packet"]["question"] is None and "edits" not in body["answer"]
    assert any(item["symbol_version_id"] == payment["symbol_version_id"] for item in body["evidence_references"])
    assert not body["validation"]["valid"]
    diff = body["proposed_diff"]
    if source_policy == "SOURCE_ALLOWED":
        assert "@@ -13,5 +13,5 @@" in diff and f"-{before}" in diff and "+        return false;" in diff
        assert "not an indexed line" not in diff
    else:
        assert not diff
    revised = client.post(f"{url}/investigations", json={
        **payload, "share_report": True, "diff_revision": {
            "instruction": "Keep my manual null guard",
            "draft": "--- a/Payment.java\n+++ b/Payment.java\n+        if (order == null) return false;\n",
        },
    })
    if source_policy == "SOURCE_ALLOWED":
        assert revised.status_code == 200, revised.text
        assert "+        if (order == null) return false;" in revised.json()["proposed_diff"]
        assert "Current draft diff" not in revised.text
        assert len(provider.requests) == 2
    else:
        assert revised.status_code == 400 and "SOURCE_ALLOWED" in revised.json()["detail"]
        assert len(provider.requests) == 1
    source = client.get(f"{url}/symbols/{payment['symbol_id']}/source", params={"revision_id": revision})
    assert before in source.json()["content"]


def test_explorer_shell_and_assets_keep_existing_api_auth(client: TestClient, monkeypatch) -> None:
    monkeypatch.setenv("API_KEYS", "test-key")
    get_settings.cache_clear()
    page = client.get("/")
    assert page.status_code == 200
    assert "Source code repository explorer" in page.text
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    for asset in ("/explorer-assets/explorer.js", "/explorer-assets/styles.css"):
        assert asset in page.text
        assert client.get(asset).status_code == 200
    assert "test-key" not in page.text
    assert client.get("/api/v1/repositories").status_code == 401
    assert client.get("/api/v1/repositories", headers={"X-API-Key": "test-key"}).status_code == 200
    assert client.get("/docs").status_code == 200


def test_explorer_question_uses_snapshot_and_links_to_stored_evidence(
    client: TestClient, scanned_fixture: ScanSummary, monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = f"{BASE}/{scanned_fixture.repository_id}"
    revision = str(scanned_fixture.revision_id)
    payment, = client.get(f"{url}/symbols", params={"q": "PaymentService.processPayment(Order)"}).json()["items"]
    payload = {
        "revision_id": revision, "target_symbol_id": payment["symbol_id"],
        "question": "What does this method do?", "include_evidence_packet": True,
    }
    disabled = client.post(f"{url}/questions", json=payload)
    assert disabled.status_code == 503 and disabled.json()["error"]["code"] == "LLM_DISABLED"
    assert client.get(f"{url}/symbols/{payment['symbol_id']}/dependencies").status_code == 200
    monkeypatch.setenv("LLM_ENABLED", "true")
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("LLM_SOURCE_POLICY", "METADATA_ONLY")
    get_settings.cache_clear()
    response = client.post(f"{url}/questions", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["revision_id"] == revision and body["model_metadata"]["provider"] == "fake"
    assert body["evidence_packet"]["target"]["symbol_version_id"] == payment["symbol_version_id"]
    assert all(section["kind"] == "INTERPRETATION" for section in body["answer"]["sections"])
    cited = {ident for section in body["answer"]["sections"] for ident in section["evidence_ids"]}
    reference = next(ref for ref in body["evidence_references"]
                     if ref["evidence_id"] in cited and ref["symbol_version_id"])
    source = client.get(f"{url}/symbols/{reference['symbol_version_id']}/source", params={"revision_id": revision})
    assert source.status_code == 200 and source.json()["content"]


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


def test_symbol_suggestions_start_with_types_and_match_inside_names(
    client: TestClient, scanned_fixture: ScanSummary,
) -> None:
    url = f"{BASE}/{scanned_fixture.repository_id}/symbols/suggestions"
    revision = {"revision_id": str(scanned_fixture.revision_id)}
    initial = client.get(url, params=revision)
    assert initial.status_code == 200
    suggestions = initial.json()
    assert 0 < len(suggestions) <= 8
    assert all("(" not in item["qualified_name"] for item in suggestions)
    matches = client.get(url, params={**revision, "q": "yMeNt(oRdEr"}).json()
    assert {item["qualified_name"].rsplit(".", 1)[-1] for item in matches} == {
        "processPayment(Order)", "processPayment(Order,String)",
    }
    assert len({item["symbol_id"] for item in matches}) == 2
    assert client.get(url, params={**revision, "q": "%"}).json() == []


def test_call_neighborhood_preserves_direction_locations_and_expands_with_a_limit(
    client: TestClient, scanned_fixture: ScanSummary,
) -> None:
    url = f"{BASE}/{scanned_fixture.repository_id}/symbols"
    payment, = [
        item for item in client.get(url, params={"q": "processPayment(Order)"}).json()["items"]
        if item["qualified_name"].endswith("PaymentService.processPayment(Order)")
    ]
    params = {
        "revision_id": str(scanned_fixture.revision_id), "direction": "INCOMING", "edge_types": "CALLS",
        "include_focus_coverage": True,
    }
    path = f"{url}/{payment['symbol_id']}/transitive"
    direct = client.get(path, params={**params, "depth": 1, "limit": 24}).json()
    call = next(edge for edge in direct["relationships"] if "OrderService.processOrder(" in edge["source"]["qualified_name"])
    assert call["target"]["symbol_id"] == payment["symbol_id"]
    assert call["site_file_path"].endswith("/OrderService.java")
    assert call["site_start_line"] == 22 and call["depth"] == 1
    expanded = client.get(path, params={**params, "depth": 2, "limit": 24}).json()
    assert any(
        edge["source"]["qualified_name"].startswith("com.example.controller.OrderController.submit(")
        and edge["target"]["symbol_id"] == call["source"]["symbol_id"] and edge["depth"] == 2
        for edge in expanded["relationships"]
    )
    limited = client.get(path, params={**params, "depth": 2, "limit": 1}).json()
    assert limited["truncated"] and len(limited["relationships"]) == 1
    outgoing = client.get(f"{url}/{call['source']['symbol_id']}/transitive", params={
        **params, "direction": "OUTGOING", "depth": 1,
    }).json()
    assert outgoing["focus_reference_status_counts"]["EXTERNAL"] >= 1
    assert call["edge_id"] in {edge["edge_id"] for edge in outgoing["relationships"]}


def test_local_folder_browser_enforces_policy_and_scope(client: TestClient, monkeypatch) -> None:
    browse = f"{BASE}/local-folders"
    monkeypatch.setenv("ALLOW_LOCAL_REPOSITORY_PATHS", "false")
    get_settings.cache_clear()
    assert client.post(browse, json={"local_path": str(FIXTURE)}).status_code == 400
    monkeypatch.setenv("ALLOW_LOCAL_REPOSITORY_PATHS", "true")
    get_settings.cache_clear()
    response = client.post(browse, json={"local_path": str(FIXTURE), "folder": PACKAGES})
    assert response.status_code == 200, response.text
    assert f"{PACKAGES}/service" in response.json()["folders"]
    for invalid in ("../", ".git", str(FIXTURE.parent), f"{PACKAGES}/missing"):
        body = {"local_path": str(FIXTURE), "folder": invalid}
        assert client.post(browse, json=body).status_code == 400
        assert client.post(BASE, json={"local_path": str(FIXTURE), "folders": [invalid]}).status_code == 400


def test_scoped_scan_keeps_full_index_and_resolves_cross_folder_call(
    client: TestClient, scanned_fixture: ScanSummary, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ALLOW_LOCAL_REPOSITORY_PATHS", "true")
    get_settings.cache_clear()
    service, model = f"{PACKAGES}/service", f"{PACKAGES}/model"
    payload = {"local_path": str(FIXTURE), "folders": [service, model, service]}
    scoped = client.post(BASE, json=payload)
    assert scoped.status_code == 201, scoped.text
    repo = scoped.json()
    assert repo["scan_folders"] == [model, service]
    assert repo["repository_id"] != str(scanned_fixture.repository_id)
    same = client.post(BASE, json={**payload, "folders": [model, service]})
    assert same.status_code == 201
    assert same.json()["repository_id"] == repo["repository_id"]
    assert client.post(BASE, json={"local_path": str(FIXTURE)}).json()["repository_id"] == str(
        scanned_fixture.repository_id
    )
    url = f"{BASE}/{repo['repository_id']}"
    started = client.post(f"{url}/scans")
    assert started.status_code == 202, started.text
    run = client.get(f"{url}/analysis-runs?limit=1").json()[0]
    assert run["status"] == "SUCCEEDED", run
    assert client.get(url).json()["active_revision_id"] == run["revision_id"]
    full = client.get(f"{BASE}/{scanned_fixture.repository_id}").json()
    assert full["active_revision_id"] == str(scanned_fixture.revision_id)
    assert not client.get(f"{url}/symbols", params={"q": "OrderController"}).json()["items"]
    methods = client.get(f"{url}/symbols", params={"q": "processPayment", "kind": "METHOD"}).json()["items"]
    payment = next(item for item in methods if item["qualified_name"].endswith("processPayment(Order)"))
    deps = client.get(f"{url}/symbols/{payment['symbol_id']}/dependencies").json()
    assert any(
        edge["target"]["qualified_name"].startswith("com.example.model.Order.") and edge["site_start_line"] > 0
        for edge in deps["callees"]
    )


def test_live_progress_does_not_invent_an_eta(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.api.routes import repositories

    monkeypatch.setenv("ALLOW_LOCAL_REPOSITORY_PATHS", "true")
    get_settings.cache_clear()
    repo = client.post(BASE, json={"local_path": str(FIXTURE), "folders": [f"{PACKAGES}/service"]}).json()
    url = f"{BASE}/{repo['repository_id']}"

    def observe(run_id, *, session_factory, settings, on_progress):
        from packages.storage.repositories.core import AnalysisRunStore

        with session_factory() as session:
            AnalysisRunStore(session).claim(run_id)
            session.commit()
        run_url = f"/api/v1/analysis-runs/{run_id}"
        current = f"{PACKAGES}/service/PaymentService.java"
        on_progress(ScanProgress(AnalysisStage.PARSING, "running", 3, 2, 2, 30, "files parsed", file_path=current))
        running = client.get(run_url).json()
        assert running["stage"] == "PARSING"
        assert running["progress"]["file_path"] == current
        assert running["progress"]["stage_remaining_seconds"] is None
        on_progress(ScanProgress(AnalysisStage.PARSING, "running", 9, 8, 10, 30, "files parsed", file_path=current))
        progress = client.get(run_url).json()["progress"]
        assert (progress["processed"], progress["total"], progress["stage_remaining_seconds"]) == (10, 30, 16)

    monkeypatch.setattr(repositories, "execute_scan", observe)
    started = client.post(f"{url}/scans")
    assert started.status_code == 202, started.text
    assert client.get(f"/api/v1/analysis-runs/{started.json()['analysis_run_id']}").json()["progress"] is None


def test_disappearing_scope_does_not_publish_a_partial_snapshot(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setenv("ALLOW_LOCAL_REPOSITORY_PATHS", "true")
    get_settings.cache_clear()
    for folder in ("main", "other"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "Demo.java").write_text(f"package {folder}; class Demo {{}}", encoding="utf-8")
    response = client.post(BASE, json={"local_path": str(tmp_path), "folders": ["main", "other"]})
    assert response.status_code == 201, response.text
    url = f"{BASE}/{response.json()['repository_id']}"
    assert client.post(f"{url}/scans").status_code == 202
    active = client.get(url).json()["active_revision_id"]
    assert active
    (tmp_path / "other").rename(tmp_path / "moved")
    assert client.post(f"{url}/scans").status_code == 202
    run = client.get(f"{url}/analysis-runs?limit=1").json()[0]
    assert run["status"] == "FAILED"
    assert run["stage"] == "DISCOVERY"
    assert "selected folder" in run["error_message"]
    assert client.get(url).json()["active_revision_id"] == active
