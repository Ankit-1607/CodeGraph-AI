"""Benchmark three full scans of a generated Java project against PostgreSQL."""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.schema import CreateSchema, DropSchema

from packages.core.config import Settings
from packages.core.enums import AnalysisRunStatus, EdgeType
from packages.graph.loader import load_revision_graph
from packages.graph.queries import get_callees
from packages.ingestion.pipeline import scan_local_repository
from packages.ingestion.progress import ScanProgress
from packages.storage.database import make_engine, make_session_factory
from packages.storage.models import Base
from packages.storage.repositories.core import EdgeStore, RevisionStore, SymbolStore

_METHODS = 8
_CALLS = 8
_PACKAGES = 12
_FIRST_CALL_LINE = 7
_PHASES = ("first", "unchanged", "edited")
_URL_ENV = "CODEGRAPH_BENCH_POSTGRES_URL"


def _package(i: int) -> str:
    return f"bench.p{i % _PACKAGES}"


def _path(i: int) -> Path:
    return Path("src", *_package(i).split("."), f"Worker{i}.java")


def _generate(root: Path, files: int) -> None:
    for i in range(files):
        previous, following = (i - 1) % files, (i + 1) % files
        body = [
            f"package {_package(i)};",
            f"import {_package(previous)}.Worker{previous};",
            f"import {_package(following)}.Worker{following};",
            f"final class Worker{i} {{",
            f"  static int accept(int value) {{ return value + {i}; }}",
        ]
        for method in range(_METHODS):
            body.append(f"  int task{method}(int value) {{")
            body.extend(
                f"    value = Worker{target}.accept(value);"
                for target in (previous, following) * (_CALLS // 2)
            )
            body.extend(("    return value;", "  }"))
        body.extend(("  void unresolved() { absent(); }", "}"))
        path = root / _path(i)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(body) + "\n", encoding="utf-8", newline="\n")

    for args in (
        ("init", "--quiet", "--template="),
        ("add", "--", "src"),
        ("-c", "user.name=Benchmark", "-c", "user.email=benchmark@example.invalid",
         "-c", "commit.gpgSign=false", "commit", "--quiet", "-m", "Generated fixture"),
    ):
        subprocess.run(["git", *args], cwd=root, check=True)


def _edit(root: Path, files: int) -> None:
    path = root / _path(0)
    source = path.read_text(encoding="utf-8")
    old = f"    value = Worker{files - 1}.accept(value);"
    assert old in source
    path.write_text(source.replace(old, "    value = Worker1.accept(value);", 1), encoding="utf-8", newline="\n")


def _peak_rss_bytes() -> int:
    if sys.platform != "win32":
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak if sys.platform == "darwin" else peak * 1024

    import ctypes
    from ctypes import wintypes

    class MemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("page_fault_count", wintypes.DWORD),
            ("peak_working_set_size", ctypes.c_size_t),
            ("working_set_size", ctypes.c_size_t),
            ("quota_peak_paged_pool_usage", ctypes.c_size_t),
            ("quota_paged_pool_usage", ctypes.c_size_t),
            ("quota_peak_non_paged_pool_usage", ctypes.c_size_t),
            ("quota_non_paged_pool_usage", ctypes.c_size_t),
            ("pagefile_usage", ctypes.c_size_t),
            ("peak_pagefile_usage", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.K32GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD)
    counters = MemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    if not kernel.K32GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError(ctypes.get_last_error())
    return counters.peak_working_set_size


def _scan(url: str, root: Path, schema: str, files: int, phase: str) -> dict[str, object]:
    # Explicit settings keep the benchmark local and identical between runs.
    settings = Settings(
        _env_file=None, database_url=url, java_resolver_mode="lexical", llm_enabled=False,
        max_repository_files=files, max_file_size_bytes=1_048_576, max_symbol_source_chars=20_000,
        embeddings_enabled=True, embedding_provider="hashing", embedding_model=None,
        embedding_dimensions=256, embedding_batch_size=64, git_history_enabled=True, git_max_commits=2000,
    )
    engine = make_engine(url).execution_options(schema_translate_map={None: schema})
    try:
        factory = make_session_factory(engine)
        seconds: dict[str, float] = {}
        peaks: dict[str, int] = {}

        def record(event: ScanProgress) -> None:
            if event.state in {"completed", "skipped"}:
                key = event.stage.value.lower()
                seconds[key] = event.stage_seconds
                peaks[key] = _peak_rss_bytes()

        start = time.perf_counter()
        summary = scan_local_repository(root, session_factory=factory, settings=settings, on_progress=record)
        wall_seconds = round(time.perf_counter() - start, 3)
        peak_rss = _peak_rss_bytes()
        assert summary.status is AnalysisRunStatus.SUCCEEDED, summary.error
        stats = summary.stats
        assert len(seconds) == 8, seconds
        assert stats["files_parsed"] == files and stats["files_skipped"] == 0
        assert stats["resolved_calls"] == files * _METHODS * _CALLS
        assert stats["unresolved_calls"] == files and stats["chunks"] == files * (_METHODS + 3)
        assert stats["git_available"] and stats["git_commits_indexed"] == (1 if phase == "first" else 0)

        with factory() as session:
            active = RevisionStore(session).get_active(summary.repository_id)
            assert active is not None and active.id == summary.revision_id
            assert EdgeStore(session).count_by_type(active.id)[EdgeType.CALLS] == stats["resolved_calls"]
            caller = SymbolStore(session).find_by_qualified_name(active.id, "bench.p0.Worker0.task0(int)")[0]
            callees = get_callees(load_revision_graph(session, active.id), caller.id)
            by_line = {
                item.edge.start_line: (item.target.qualified_name, item.edge.file_path, item.edge.end_line)
                for item in callees
            }
            targets = [files - 1, 1] * (_CALLS // 2)
            if phase == "edited":
                targets[0] = 1
            assert by_line == {
                line: (f"{_package(target)}.Worker{target}.accept(int)", _path(0).as_posix(), line)
                for line, target in enumerate(targets, _FIRST_CALL_LINE)
            }, by_line

        inc = stats["incremental"]
        assert isinstance(inc, dict)
        assert (inc["added"], inc["changed"], inc["unchanged"]) == {
            "first": (files, files, 0),
            "unchanged": (0, 0, files),
            "edited": (0, 1, files - 1),
        }[phase]
        return {
            "phase": phase, "wall_seconds": wall_seconds, "stage_seconds": seconds,
            "peak_rss_bytes": peak_rss, "rss_high_water_by_stage_bytes": peaks,
            **{key: stats[key] for key in (
                "files_parsed", "source_bytes", "symbols", "references", "edges", "edges_by_type",
                "resolver_coverage", "resolution", "findings", "chunks", "embeddings_reused", "embeddings_computed",
                "git_commits_indexed",
            )},
            "verified_active_revision": str(summary.revision_id),
        }
    finally:
        engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--files", type=int, default=1200)
    parser.add_argument("--scan", nargs=3, metavar=("ROOT", "SCHEMA", "PHASE"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    url = os.getenv(_URL_ENV)
    if not url or not url.startswith("postgresql+psycopg://"):
        parser.error(f"set {_URL_ENV} to a PostgreSQL test URL (postgresql+psycopg)")
    if args.files < 4:
        parser.error("--files must be at least 4")
    if args.scan is not None:
        root, schema, phase = args.scan
        print(json.dumps(_scan(url, Path(root), schema, args.files, phase)), flush=True)
        return

    schema = f"codegraph_bench_{uuid4().hex}"
    engine = make_engine(url)
    try:
        with engine.begin() as connection:
            version = connection.scalar(text("SELECT version()"))
            connection.execute(CreateSchema(schema))
        try:
            Base.metadata.create_all(engine.execution_options(schema_translate_map={None: schema}))
            with tempfile.TemporaryDirectory(prefix="codegraph-bench-") as tmp:
                root = Path(tmp)
                _generate(root, args.files)
                print(json.dumps({
                    "os": platform.platform(), "processor": platform.processor(), "logical_cpus": os.cpu_count(),
                    "python": platform.python_version(), "postgresql": version, "resolver": "lexical",
                    "static_analysis": True, "embedding_provider": "hashing", "embedding_dimensions": 256,
                    "embedding_batch_size": 64, "git_history": True, "files": args.files,
                    "methods_per_file_with_calls": _METHODS, "calls_per_method": _CALLS,
                }), flush=True)
                for phase in _PHASES:
                    if phase == "edited":
                        _edit(root, args.files)
                    subprocess.run([
                        sys.executable, "-m", "scripts.benchmark_scan", "--files", str(args.files),
                        "--scan", str(root), schema, phase,
                    ], check=True)
        finally:
            with engine.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
