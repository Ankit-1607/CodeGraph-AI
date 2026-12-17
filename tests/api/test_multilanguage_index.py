import json

import pytest
from sqlalchemy import select

from packages.core.config import get_settings
from packages.ingestion.filters import detect_language
from packages.ingestion.pipeline import scan_local_repository
from packages.storage.models.core import SymbolRow


@pytest.mark.parametrize(
    ("language", "batch_size"),
    [(language, 0) for language in ("JAVA", "PYTHON", "C", "CPP", "JAVASCRIPT", "TYPESCRIPT")]
    + [(None, 0), (None, 2)],
    ids=["java", "python", "c", "cpp", "javascript", "typescript", "mixed", "mixed-batched"],
)
def test_small_checkout_publishes_queryable_dependencies(
    client, tmp_path, session_factory, test_settings, monkeypatch, language, batch_size,
):
    sources = {
        "JavaExample.java": "class JavaExample { void entry() { target(); } void target() {} }",
        "pkg/__init__.py": "",
        "pkg/worker.py": "def python_worker():\n    return 1\n",
        "pkg/main.py": (
            "from .worker import python_worker as worker\n"
            "def python_entry():\n    return worker()\n"
            "def shadowed(worker):\n    return worker()\n"
        ),
        "include/native.h": "int c_worker(void);\n",
        "native.c": "#include <native.h>\nint c_worker(void) { return 2; }\n",
        "app.c": (
            "#include <native.h>\n#ifdef ENABLE_WORK\n"
            "int c_entry(void) { return c_worker(); }\n#endif\n"
        ),
        "overload.hpp": "int cpp_worker(int);\nint cpp_worker(double);\n",
        "overload.cpp": '#include "overload.hpp"\nint cpp_worker(int x) { return x; }\n'
                        "int cpp_worker(double x) { return 0; }\n",
        "app.cpp": '#include "overload.hpp"\nint cpp_entry() { return cpp_worker(1); }\n',
        "worker.ts": "export const ts_worker = (): number => 3;\n",
        "worker.js": "export function js_worker() { return 4; }\n",
        "app.ts": "import * as lib from './worker.ts';\nexport function ts_entry() { return lib.ts_worker(); }\n",
        "app.js": (
            "import { js_worker as work } from './worker.js';\n"
            "export function js_entry() { const value = work(); return value; }\n"
        ),
    }
    if language:
        sources = {path: content for path, content in sources.items() if detect_language(path).value == language}
    for name, content in sources.items():
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")
    commands = [
        {
            "directory": str(tmp_path), "file": name,
            "arguments": ["clang", "-I", "include", "-DENABLE_WORK", "-c", name],
        }
        for name in ("native.c", "app.c", "overload.cpp", "app.cpp")
        if name in sources
    ]
    if commands:
        (tmp_path / "compile_commands.json").write_text(json.dumps(commands), encoding="utf-8")
    settings = test_settings.model_copy(update={"lexical_scan_batch_files": batch_size})
    summary = scan_local_repository(tmp_path, session_factory=session_factory, settings=settings)
    assert summary.status == "SUCCEEDED", summary.error
    assert summary.stats.get("lexical_scan_batch_files", 0) == batch_size
    counts = {
        "JAVA": 1, "PYTHON": 3, "C": 3, "CPP": 3, "JAVASCRIPT": 2, "TYPESCRIPT": 2,
    }
    assert summary.stats["files_by_language"] == ({language: counts[language]} if language else counts)
    with session_factory() as session:
        assert set(session.scalars(select(SymbolRow.language))) == set(summary.stats["files_by_language"])
    url = f"/api/v1/repositories/{summary.repository_id}"
    assert client.get(url).json()["active_revision_id"] == str(summary.revision_id)

    def symbol(name):
        response = client.get(f"{url}/symbols", params={"q": name})
        assert response.status_code == 200, response.text
        return next(item for item in response.json()["items"] if item["name"] == name)

    for entry, target, path, line in (
        ("python_entry", "python_worker", "pkg/main.py", 3),
        ("c_entry", "c_worker", "app.c", 3),
        ("cpp_entry", "cpp_worker", "app.cpp", 2),
        ("js_entry", "js_worker", "app.js", 2),
        ("ts_entry", "ts_worker", "app.ts", 2),
        ("entry", "target", "JavaExample.java", 1),
    ):
        if path not in sources:
            continue
        entry_url = f"{url}/symbols/{symbol(entry)['symbol_id']}"
        result = client.get(f"{entry_url}/dependencies").json()
        call, = result["callees"]
        assert call["target"]["name"] == target
        assert (call["site_file_path"], call["site_start_line"]) == (path, line)
        target_url = f"{url}/symbols/{call['target']['symbol_id']}"
        source = client.get(f"{target_url}/source").json()["content"]
        assert target in source
        if entry == "cpp_entry":
            assert "int x" in source and "double x" not in source
        impact = client.get(f"{target_url}/impact").json()
        assert any(item["symbol"]["name"] == entry for item in impact["direct"])

    if "pkg/main.py" not in sources:
        return
    shadowed_url = f"{url}/symbols/{symbol('shadowed')['symbol_id']}"
    assert not client.get(f"{shadowed_url}/dependencies").json()["callees"]
    search = client.post(f"{url}/search", json={"query": "python worker", "expand_graph": False})
    assert search.status_code == 200 and search.json()["hits"]

    worker_path = "pkg/worker.py"
    (tmp_path / worker_path).write_text("def replacement():\n    return 1\n", encoding="utf-8")
    monkeypatch.setenv("ALLOW_LOCAL_REPOSITORY_PATHS", "true")
    monkeypatch.setenv("LEXICAL_SCAN_BATCH_FILES", str(batch_size))
    get_settings.cache_clear()
    queued = client.post(f"{url}/scans", json={"files": [worker_path]})
    assert queued.status_code == 202, queued.text
    refreshed = client.get(f"/api/v1/analysis-runs/{queued.json()['analysis_run_id']}").json()
    assert refreshed["status"] == "SUCCEEDED", refreshed
    assert refreshed["stats"]["partial_refresh"] == {"files_read_from_disk": 1, "files_retained": len(sources) - 1}
    entry_url = f"{url}/symbols/{symbol('python_entry')['symbol_id']}"
    dependencies = client.get(f"{entry_url}/dependencies").json()
    assert not dependencies["callees"] and dependencies["unresolved_reference_count"] > 0
