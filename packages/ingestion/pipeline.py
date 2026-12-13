"""Full-scan pipeline: local repository -> parse -> resolve -> persist -> publish revision."""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from itertools import batched
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from sqlalchemy.orm import Session, sessionmaker

from packages.core.config import Settings, get_settings
from packages.core.enums import (
    AnalysisRunStatus,
    AnalysisStage,
    EdgeType,
    Language,
    ParseStatus,
    ResolutionStatus,
    SymbolKind,
)
from packages.core.exceptions import IngestionError
from packages.core.models.ccim import ParsedFile, ParseDiagnostic
from packages.graph.builder import RevisionGraph
from packages.graph.loader import load_revision_graph
from packages.ingestion.errors import scan_error
from packages.ingestion.git import inspect_git
from packages.ingestion.progress import ScanMonitor, ScanProgress
from packages.ingestion.scanner import (
    DiscoveredFile,
    discover_files,
    prepare_refresh,
    read_source,
    refresh_path,
    resolve_repository_root,
)
from packages.parsers.registry import get_parser_for_language
from packages.resolvers.base import DerivedEdge, ResolvedReference, SymbolKey
from packages.resolvers.bindings import BindingIndex, resolve_bindings
from packages.resolvers.java.hybrid_resolver import JavaSemanticResolver
from packages.resolvers.java.resolver import JavaResolver
from packages.storage.database import get_session_factory
from packages.storage.models.core import FileRow, SymbolVersionRow
from packages.storage.repositories.core import (
    AnalysisRunStore,
    EdgeStore,
    FileStore,
    ReferenceStore,
    RepositoryStore,
    RevisionStore,
    SymbolStore,
)

logger = logging.getLogger(__name__)

_GRAPH_BATCH_SIZE = 2000
_SOURCE_BATCH_SIZE = 500
_NATIVE_LANGUAGES = frozenset({Language.C, Language.CPP})
_SYMBOL_STATS = (
    (SymbolKind.CLASS, "classes"),
    (SymbolKind.INTERFACE, "interfaces"),
    (SymbolKind.ENUM, "enums"),
    (SymbolKind.METHOD, "methods"),
    (SymbolKind.FUNCTION, "functions"),
    (SymbolKind.CONSTRUCTOR, "constructors"),
    (SymbolKind.FIELD, "fields"),
)
_CALL_STAT_BY_STATUS = {
    ResolutionStatus.RESOLVED: "resolved_calls",
    ResolutionStatus.AMBIGUOUS: "ambiguous_calls",
    ResolutionStatus.EXTERNAL: "external_calls",
}

_SOURCE_KINDS = {
    SymbolKind.CLASS,
    SymbolKind.INTERFACE,
    SymbolKind.ENUM,
    SymbolKind.METHOD,
    SymbolKind.CONSTRUCTOR,
    SymbolKind.FIELD,
    SymbolKind.FUNCTION,
}


@dataclass
class ScanSummary:
    repository_id: uuid.UUID
    repository_name: str
    analysis_run_id: uuid.UUID
    revision_id: uuid.UUID
    commit_sha: str | None
    status: AnalysisRunStatus
    stats: dict[str, object] = field(default_factory=dict)
    error: str | None = None

    def format(self) -> str:
        s = self.stats
        lines = [
            f"Repository scanned: {self.repository_name}",
            f"Repository id: {self.repository_id}",
            f"Revision: {self.commit_sha or self.revision_id}",
            f"Revision id: {self.revision_id}",
            f"Files discovered: {s.get('files_discovered', 0)}",
            f"Files skipped: {s.get('files_skipped', 0)}",
            f"Source files parsed: {s.get('files_parsed', 0)} "
            f"(partial: {s.get('files_partial', 0)}, failed: {s.get('files_failed', 0)})",
            f"Classes: {s.get('classes', 0)}",
            f"Interfaces: {s.get('interfaces', 0)}",
            f"Methods: {s.get('methods', 0)}",
            f"Fields: {s.get('fields', 0)}",
            f"Imports: {s.get('imports', 0)}",
            f"Call sites: {s.get('call_sites', 0)}",
            f"Resolved calls: {s.get('resolved_calls', 0)}",
            f"Ambiguous calls: {s.get('ambiguous_calls', 0)}",
            f"Unresolved calls: {s.get('unresolved_calls', 0)}",
            f"External calls: {s.get('external_calls', 0)}",
            f"Edges persisted: {s.get('edges', 0)} {s.get('edges_by_type', {})}",
            f"Duration: {s.get('duration_seconds', 0)}s",
            f"Analysis status: {self.status}",
        ]
        if self.error:
            lines.append(f"Error: {self.error}")
        return "\n".join(lines)


def scan_local_repository(
    path: str | Path,
    *,
    name: str | None = None,
    repository_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
    session_factory: sessionmaker[Session] | None = None,
    settings: Settings | None = None,
    on_progress: Callable[[ScanProgress], None] | None = None,
) -> ScanSummary:
    settings = settings or get_settings()
    factory = session_factory or get_session_factory()
    root = resolve_repository_root(path)
    git = inspect_git(root)

    # Commit the run and BUILDING revision so their state is visible during the scan.
    with factory() as s:
        repos = RepositoryStore(s)
        if repository_id is not None:
            repo = repos.get(repository_id)
        else:
            repo = repos.find_by_local_path(str(root)) or repos.create(
                name or root.name,
                remote_url=git.remote_url,
                default_branch=git.branch_name,
                local_path=str(root),
            )
        runs = AnalysisRunStore(s)
        if run_id is None:
            run = runs.create(repo.id)
            runs.start(run, AnalysisStage.DISCOVERY)
        else:
            run = runs.get(run_id)
            if run is None or run.repository_id != repo.id or run.status != AnalysisRunStatus.RUNNING:
                raise IngestionError("scan requires a claimed analysis run for this repository")
        selection = run.selection
        commit_sha = git.commit_sha if selection is None else None
        revision = RevisionStore(s).create(
            repo.id, commit_sha=commit_sha, branch_name=git.branch_name, analysis_run_id=run.id
        )
        run.revision_id = revision.id
        s.commit()
        repo_id, repo_name, run_id, rev_id = repo.id, repo.name, run.id, revision.id
        folders = tuple((repo.metadata_ or {}).get("scan_folders", ()))

    monitor = ScanMonitor(on_progress)
    try:
        with factory() as s:
            runs = AnalysisRunStore(s)
            run = runs.get(run_id)
            assert run is not None

            def set_stage(next_stage: AnalysisStage) -> None:
                monitor.begin(next_stage)
                if next_stage != AnalysisStage.DISCOVERY:
                    runs.set_stage(run, next_stage)

            stats = _execute(s, set_stage, repo_id, rev_id, root, settings, monitor, folders, selection)
            RevisionStore(s).publish(RevisionStore(s).get(rev_id))
            stats["duration_seconds"] = round(time.perf_counter() - monitor.started, 3)
            stats["stage_seconds"] = {
                **monitor.timings, "publishing": round(time.perf_counter() - monitor.stage_started, 3),
            }
            AnalysisRunStore(s).succeed(run, stats)
            s.commit()
    except Exception as exc:  # noqa: BLE001 - failure must be recorded, then surfaced
        stage = monitor.stage
        code, error = scan_error(stage, exc)
        logger.error("scan.failed", extra={"analysis_run_id": str(run_id), "stage": stage, "error": error})
        with factory() as s:
            RevisionStore(s).mark_failed(RevisionStore(s).get(rev_id))
            run = AnalysisRunStore(s).get(run_id)
            if run is not None:
                AnalysisRunStore(s).set_stage(run, stage)
                AnalysisRunStore(s).fail(run, code, error)
            s.commit()
        monitor.emit("failed", detail=error)
        return ScanSummary(
            repo_id, repo_name, run_id, rev_id, commit_sha, AnalysisRunStatus.FAILED, {}, error=error
        )
    monitor.emit("completed")
    return ScanSummary(repo_id, repo_name, run_id, rev_id, commit_sha, AnalysisRunStatus.SUCCEEDED, stats)


# -- stages --------------------------------------------------------------------------------


def _execute(
    session: Session,
    set_stage: Callable[[AnalysisStage], None],
    repo_id: uuid.UUID,
    rev_id: uuid.UUID,
    root: Path,
    settings: Settings,
    monitor: ScanMonitor,
    folders: tuple[str, ...],
    selection: dict[str, list[str]] | None,
) -> dict[str, object]:
    set_stage(AnalysisStage.DISCOVERY)
    batch_size = settings.lexical_scan_batch_files
    if batch_size and settings.java_resolver_mode != "lexical":
        raise IngestionError("LEXICAL_SCAN_BATCH_FILES requires JAVA_RESOLVER_MODE=lexical")
    retained: dict[str, uuid.UUID] = {}
    previous_files = ()
    store = FileStore(session)
    selected = None
    candidates = None
    if selection is not None:
        previous = RevisionStore(session).resolve(repo_id, None)
        previous_files = store.snapshot_metadata(previous.id)
        selected, existing = prepare_refresh(root, selection, folders, (path for _, path, *_ in previous_files))
        candidates = existing.candidates(root)
    discovery = discover_files(
        root, max_file_size_bytes=settings.max_file_size_bytes, max_files=settings.max_repository_files,
        folders=folders, candidates=candidates,
        on_file=lambda path, seen: monitor.emit("running", seen, unit="files inspected", file_path=path),
    )
    refreshed = len(discovery.files)
    if selection is None and folders and not refreshed:
        raise IngestionError("no supported source files were found in the selected folders")
    skipped = dict(Counter(item.reason for item in discovery.skipped))
    if selected is not None:
        if skipped.keys() - {"unsupported_language"}:
            raise IngestionError("selected files could not all be read within scan limits; review the paths and limits")
        from_disk = {Path(file.path) for file in discovery.files}
        for file_id, relative, language, size, digest, has_content in previous_files:
            path = Path(relative)
            if selected.includes(path):
                if path not in from_disk and refresh_path(root, relative)[1]:
                    raise IngestionError("an indexed file in the selection was skipped; retry after checking its path")
                continue
            if not has_content:
                raise IngestionError("an unchanged file has no stored source; rebuild the entire index first")
            retained[relative] = file_id
            discovery.files.append(DiscoveredFile(relative, root / path, Language(language), size, digest))
        if len(discovery.files) > settings.max_repository_files:
            raise IngestionError("the combined snapshot exceeds MAX_REPOSITORY_FILES")
        discovery.files.sort(key=lambda file: file.path)
    del previous_files
    file_count = len(discovery.files)
    stats: dict[str, object] = {
        "files_discovered": file_count,
        "files_skipped": len(discovery.skipped),
        "files_seen": discovery.total_seen,
        "files_skipped_by_reason": skipped,
        "source_bytes": sum(f.size_bytes for f in discovery.files),
    }
    stats["incremental"] = _diff_against_previous(session, repo_id, rev_id, discovery.files)
    if selection is not None:
        stats["partial_refresh"] = {"files_read_from_disk": refreshed, "files_retained": len(retained)}
    monitor.emit(
        "completed", refreshed, discovery.total_seen, "files accepted", f"Skipped: {skipped}" if skipped else None
    )

    def read_batch(batch: tuple[DiscoveredFile, ...]) -> Iterator[tuple[DiscoveredFile, str]]:
        ids = [retained[f.path] for f in batch if f.path in retained]
        contents = store.source_contents(ids) if ids else {}
        for f in batch:
            if (file_id := retained.get(f.path)) is not None:
                source = contents.get(file_id)
                if source is None:
                    raise IngestionError("an unchanged file has no stored source; rebuild the entire index first")
            else:
                if selection is not None:
                    path, exists = refresh_path(root, f.path)
                    if not exists or path.as_posix() != f.path:
                        raise IngestionError("a selected file moved during refresh; retry after saving edits")
                source = read_source(f, verify_hash=bool(batch_size) or selection is not None)
            yield f, source

    languages = Counter(f.language.value for f in discovery.files)
    stats["files_by_language"] = dict(languages)
    with ExitStack() as stack:
        native_files = [f for f in discovery.files if f.language in _NATIVE_LANGUAGES]
        native = None
        if native_files:
            from packages.parsers.native import NativeProject

            stage = Path(stack.enter_context(TemporaryDirectory(prefix="codegraph-native-"))).resolve()
            native = NativeProject(root, stage, (
                (f.path, source) for batch in batched(native_files, _SOURCE_BATCH_SIZE)
                for f, source in read_batch(batch)
            ))

        def parse_batch(batch: tuple[DiscoveredFile, ...]) -> Iterator[tuple[DiscoveredFile, ParsedFile, str]]:
            if native is None:
                for f, source in read_batch(batch):
                    yield f, _parse(f, source), source
                return
            ordinary = iter(read_batch(tuple(f for f in batch if f.language not in _NATIVE_LANGUAGES)))
            for f in batch:
                if f.language in _NATIVE_LANGUAGES:
                    source = native.source(f.path)
                    yield f, native.parse(source, f.path, f.language), source
                else:
                    _, source = next(ordinary)
                    yield f, _parse(f, source), source

        build_graph = _batched_lexical_graph if batch_size else _in_memory_graph
        stats.update(build_graph(
            session, set_stage, repo_id, rev_id, discovery.files, settings, monitor, parse_batch,
            native.warnings if native else [],
        ))

    set_stage(AnalysisStage.STATIC_ANALYSIS)
    from packages.static_analysis import analyze_revision

    graph = load_revision_graph(session, rev_id) if not batch_size else None
    analysis = analyze_revision(session, repo_id, rev_id, graph=graph, batch_files=batch_size)
    stats.update(analysis)
    detail = f"{analysis['findings']} static findings."
    if any(language != Language.JAVA for language in languages):
        detail += " Java-specific rules are not run on other languages."
    monitor.emit("completed", file_count, file_count, "files analyzed", detail)

    set_stage(AnalysisStage.INDEXING)
    if settings.embeddings_enabled:
        indexing = _index_revision(session, repo_id, rev_id, graph, settings, monitor, file_count)
        stats.update(indexing)
        monitor.emit("completed", detail=f"{indexing['chunks']} chunks indexed.")
    else:
        stats.update({"chunks": 0, "embeddings": 0})
        monitor.emit("skipped", detail="Embeddings disabled; no chunks or embeddings indexed.")
    del graph

    set_stage(AnalysisStage.GIT_HISTORY)
    if settings.git_history_enabled:
        from packages.git_intelligence import index_history

        history = index_history(session, repo_id, root, max_commits=settings.git_max_commits)
        stats.update(history)
        if history["git_available"]:
            monitor.emit(
                "completed",
                detail=f"{history['git_commits_indexed']} new commits indexed (limit: {settings.git_max_commits}).",
            )
        else:
            monitor.emit("skipped", detail="No readable Git history; no commits indexed.")
    else:
        monitor.emit("skipped", detail="Git history disabled; no commits indexed.")

    set_stage(AnalysisStage.PUBLISHING)
    return stats


def _in_memory_graph(
    session: Session,
    set_stage: Callable[[AnalysisStage], None],
    repo_id: uuid.UUID,
    rev_id: uuid.UUID,
    files: list[DiscoveredFile],
    settings: Settings,
    monitor: ScanMonitor,
    parse_batch: Callable[[tuple[DiscoveredFile, ...]], Iterator[tuple[DiscoveredFile, ParsedFile, str]]],
    warnings: list[str],
) -> dict[str, object]:
    stats: dict[str, object] = {}
    file_count = len(files)
    set_stage(AnalysisStage.PARSING)
    parsed: list[tuple[DiscoveredFile, ParsedFile, str]] = []
    monitor.emit("running", 0, file_count, "files parsed")
    for batch in batched(files, _SOURCE_BATCH_SIZE):
        for f, result, source in parse_batch(batch):
            monitor.emit("running", len(parsed), file_count, "files parsed", file_path=f.path)
            parsed.append((f, result, source))
    stats["files_parsed"] = sum(1 for _, p, _ in parsed if p.parse_status is ParseStatus.SUCCESS)
    stats["files_partial"] = sum(1 for _, p, _ in parsed if p.parse_status is ParseStatus.PARTIAL)
    stats["files_failed"] = sum(1 for _, p, _ in parsed if p.parse_status is ParseStatus.FAILED)

    file_rows = _persist_files(session, repo_id, rev_id, parsed)
    key_to_version = _persist_symbols(session, repo_id, rev_id, parsed, file_rows, settings)
    for kind, label in _SYMBOL_STATS:
        stats[label] = sum(1 for _, p, _ in parsed if p is not None for s in p.symbols if s.kind is kind)
    stats["imports"] = sum(len(p.imports) for _, p, _ in parsed)
    stats["symbols"] = len(key_to_version)
    monitor.emit(
        "completed", file_count, file_count, "files processed",
        f"Clean: {stats['files_parsed']}; partial: {stats['files_partial']}; failed: {stats['files_failed']}",
    )

    set_stage(AnalysisStage.RESOLVING)
    java = [p for _, p, _ in parsed if p.language is Language.JAVA]
    other = [p for _, p, _ in parsed if p.language is not Language.JAVA]
    resolution = resolve_bindings(other) if other or not java else None
    if java:
        resolver = JavaSemanticResolver(
            mode=settings.java_resolver_mode,
            jar_path=settings.java_resolver_jar,
            timeout_seconds=settings.java_resolver_timeout_seconds,
            max_files=settings.java_resolver_max_files,
            max_source_bytes=settings.java_resolver_max_source_bytes,
        )
        java_resolution = resolver.resolve(
            java, sources={p.path: text for _, p, text in parsed if p.language is Language.JAVA},
        )
        if resolution is not None:
            java_resolution.references.extend(resolution.references)
            java_resolution.resolver_name = "multi-language"
        resolution = java_resolution
    assert resolution is not None
    resolution.warnings.extend(warnings)
    resolution.warnings.extend(_binding_warnings({p.language for p in other}))
    stats["resolution"] = resolution.status_counts()
    stats["resolver_name"] = resolution.resolver_name
    stats["resolver_version"] = resolution.resolver_version
    stats["resolver_warnings"] = resolution.warnings
    calls = sum(ref.reference_kind.value == "CALL" for _, p, _ in parsed for ref in p.references)
    java_calls = calls if not other else sum(ref.reference_kind.value == "CALL" for p in java for ref in p.references)
    stats["resolver_coverage"] = {
        "mode": "mixed" if java and other else "static" if other else settings.java_resolver_mode,
        "call_sites": calls,
        "semantic_calls_reported": resolution.semantic_calls_reported,
        "semantic_calls_applied": resolution.semantic_calls_applied,
    }
    coverage = f"{calls} call sites analyzed."
    if java:
        unit = "Java calls" if other else "calls"
        coverage += (
            f" Java mode: {settings.java_resolver_mode}; semantic results for "
            f"{resolution.semantic_calls_reported}/{java_calls} {unit}; applied to "
            f"{resolution.semantic_calls_applied}/{java_calls} {unit} (other Java calls retain lexical analysis)."
        )
    monitor.emit("completed", len(resolution.references), unit="references analyzed",
                 detail=" ".join([coverage, *resolution.warnings]))
    del java, other

    set_stage(AnalysisStage.GRAPH)
    resolved_by_file: dict[str, list[ResolvedReference]] = {}
    for ref in resolution.references:
        resolved_by_file.setdefault(ref.file_path, []).append(ref)
    edge_stats = _persist_references_and_edges(
        session, rev_id, ((p, file_rows[f.path].id, resolved_by_file.get(f.path, ())) for f, p, _ in parsed),
        {key: row.id for key, row in key_to_version.items()}, resolution.derived_edges,
        resolution.resolver_name, resolution.resolver_version, monitor, file_count,
    )
    stats.update(edge_stats)
    monitor.emit("completed", file_count, file_count, "files persisted",
                 f"{edge_stats['references']} references; {edge_stats['edges']} edges")
    return stats


def _batched_lexical_graph(
    session: Session,
    set_stage: Callable[[AnalysisStage], None],
    repo_id: uuid.UUID,
    rev_id: uuid.UUID,
    files: list[DiscoveredFile],
    settings: Settings,
    monitor: ScanMonitor,
    parse_batch: Callable[[tuple[DiscoveredFile, ...]], Iterator[tuple[DiscoveredFile, ParsedFile, str]]],
    warnings: list[str],
) -> dict[str, object]:
    resolver = JavaResolver()
    bindings = BindingIndex()
    languages = {f.language for f in files}
    others = languages - {Language.JAVA}
    warnings = [*warnings, *_binding_warnings(others)]
    mixed = bool(others) and Language.JAVA in languages
    resolver_name = "multi-language" if mixed else "static-bindings" if others else resolver.name
    resolver_version = "1" if others and not mixed else resolver.version
    versions: dict[SymbolKey, uuid.UUID] = {}
    statuses: Counter[ParseStatus] = Counter()
    kinds: Counter[SymbolKind] = Counter()
    resolution: Counter[str] = Counter()
    imports = 0
    total = len(files)
    set_stage(AnalysisStage.PARSING)
    monitor.emit("running", 0, total, "files parsed")

    with TemporaryFile(mode="w+", encoding="utf-8") as spool:
        def parse_batches() -> Iterator[ParsedFile]:
            nonlocal imports
            allocated_keys: set[str] = set()
            processed = 0
            for batch in batched(files, settings.lexical_scan_batch_files):
                monitor.emit("running", processed, total, "files parsed", file_path=batch[0].path)
                parsed = list(parse_batch(batch))
                rows = _persist_files(session, repo_id, rev_id, parsed)
                batch_versions = _persist_symbols(session, repo_id, rev_id, parsed, rows, settings, allocated_keys)
                versions.update((key, row.id) for key, row in batch_versions.items())
                for f, p, _ in parsed:
                    spool.write(f"{rows[f.path].id}\t{p.model_dump_json(exclude_defaults=True)}\n")
                    statuses[p.parse_status] += 1
                    kinds.update(symbol.kind for symbol in p.symbols)
                    imports += len(p.imports)
                    if p.language is Language.JAVA:
                        yield p
                    else:
                        bindings.add(p)
                del parsed, rows, batch_versions
                processed += len(batch)
                monitor.emit("running", processed, total, "files parsed")
            monitor.emit(
                "completed", total, total, "files processed",
                f"Clean: {statuses[ParseStatus.SUCCESS]}; partial: {statuses[ParseStatus.PARTIAL]}; "
                f"failed: {statuses[ParseStatus.FAILED]}",
            )
            set_stage(AnalysisStage.RESOLVING)

        prepared = resolver.prepare(parse_batches())
        monitor.emit("completed", total, total, "files indexed",
                     "Repository-wide static declarations linked. Calls are resolved during graph persistence.")
        set_stage(AnalysisStage.GRAPH)
        spool.seek(0)

        def resolved_files() -> Iterator[tuple[ParsedFile, uuid.UUID, Iterable[ResolvedReference]]]:
            for line in spool:
                file_id, payload = line.split("\t", 1)
                parsed = ParsedFile.model_validate_json(payload)
                references = prepared.references if parsed.language is Language.JAVA else bindings.references
                refs = list(references(parsed))
                resolution.update(ref.status.value for ref in refs)
                yield parsed, uuid.UUID(file_id), refs

        stats = _persist_references_and_edges(
            session, rev_id, resolved_files(), versions, prepared.overrides(),
            resolver_name, resolver_version, monitor, total,
        )
    monitor.emit("completed", total, total, "files persisted",
                 f"{stats['references']} references; {stats['edges']} edges")
    return {
        **stats,
        "files_parsed": statuses[ParseStatus.SUCCESS],
        "files_partial": statuses[ParseStatus.PARTIAL],
        "files_failed": statuses[ParseStatus.FAILED],
        **{label: kinds[kind] for kind, label in _SYMBOL_STATS},
        "symbols": len(versions),
        "imports": imports,
        "resolution": dict(resolution),
        "resolver_name": resolver_name,
        "resolver_version": resolver_version,
        "resolver_warnings": warnings,
        "resolver_coverage": {
            "mode": "mixed" if mixed else "static" if others else "lexical",
            "call_sites": stats["call_sites"],
            "semantic_calls_reported": 0, "semantic_calls_applied": 0,
        },
        "lexical_scan_batch_files": settings.lexical_scan_batch_files,
    }


def _binding_warnings(languages: set[Language]) -> list[str]:
    warnings = []
    if Language.PYTHON in languages:
        warnings.append("Python uses static bindings; dynamic dispatch and uncertain imports may be unresolved.")
    if languages & {Language.JAVASCRIPT, Language.TYPESCRIPT}:
        warnings.append("JavaScript/TypeScript resolution uses explicit relative ES module bindings.")
    return warnings


def _diff_against_previous(
    session: Session, repo_id: uuid.UUID, rev_id: uuid.UUID, files: list[DiscoveredFile]
) -> dict[str, object]:
    """Content-hash diff against the previously active revision (foundation for incremental work)."""
    previous = RevisionStore(session).get_active(repo_id)
    if previous is None or previous.id == rev_id:
        return {"previous_revision_id": None, "changed": len(files), "unchanged": 0, "added": len(files), "removed": 0}
    old = FileStore(session).hash_map(previous.id)
    new = {f.path: f.content_hash for f in files}
    added = [p for p in new if p not in old]
    removed = [p for p in old if p not in new]
    changed = [p for p in new if p in old and old[p] != new[p]]
    unchanged = len(new) - len(added) - len(changed)
    return {
        "previous_revision_id": str(previous.id),
        "added": len(added),
        "removed": len(removed),
        "changed": len(changed),
        "unchanged": unchanged,
        "changed_paths": (added + changed)[:50],
    }


def _index_revision(
    session: Session,
    repo_id: uuid.UUID,
    rev_id: uuid.UUID,
    graph: RevisionGraph | None,
    settings: Settings,
    monitor: ScanMonitor,
    total_files: int,
) -> dict[str, object]:
    from packages.chunking import build_chunks, chunk_batches, persist_chunks
    from packages.embeddings import build_embedding_provider, embed_chunks

    provider = build_embedding_provider(settings)
    if graph is not None:
        versions = list(SymbolStore(session).list_versions(rev_id))
        batches = iter(((total_files, build_chunks(versions, graph)),))
    else:
        batches = chunk_batches(session, rev_id, settings.lexical_scan_batch_files)
    totals = Counter(chunks=0, embeddings=0, embeddings_computed=0, embeddings_reused=0)
    processed = 0
    for file_count, chunks in batches:
        rows = persist_chunks(session, repo_id, rev_id, chunks)
        totals["chunks"] += len(rows)
        totals.update(embed_chunks(session, provider, repo_id, rev_id, rows, batch_size=settings.embedding_batch_size))
        processed += file_count
        monitor.emit("running", processed, total_files, "files indexed")
    return {**totals, "embedding_model": provider.model_name}


def _parse(f: DiscoveredFile, source: str) -> ParsedFile:
    parser = get_parser_for_language(f.language)
    if parser is None:
        return ParsedFile(path=f.path, language=f.language, parse_status=ParseStatus.SKIPPED)
    try:
        return parser.parse(source, f.path)
    except Exception as exc:  # noqa: BLE001 - one bad file must not fail the scan
        logger.warning("parse.failed", extra={"path": f.path, "error_type": type(exc).__name__})
        return ParsedFile(
            path=f.path,
            language=f.language,
            parse_status=ParseStatus.FAILED,
            diagnostics=[ParseDiagnostic(message=f"parser crashed: {type(exc).__name__}")],
            parser_name=parser.name,
            parser_version=parser.version,
        )


def _persist_files(
    session: Session, repo_id: uuid.UUID, rev_id: uuid.UUID, parsed: list[tuple[DiscoveredFile, ParsedFile, str]]
) -> dict[str, FileRow]:
    rows: dict[str, FileRow] = {}
    for f, p, source in parsed:
        rows[f.path] = FileRow(
            repository_id=repo_id,
            revision_id=rev_id,
            path=f.path,
            language=f.language.value,
            content_hash=f.content_hash,
            size_bytes=f.size_bytes,
            line_count=p.line_count,
            parse_status=p.parse_status.value,
            package=p.package,
            content=source,
            diagnostics=[d.model_dump(mode="json") for d in p.diagnostics] or None,
        )
    FileStore(session).add_all(rows.values())
    return rows


def _persist_symbols(
    session: Session,
    repo_id: uuid.UUID,
    rev_id: uuid.UUID,
    parsed: list[tuple[DiscoveredFile, ParsedFile, str]],
    file_rows: dict[str, FileRow],
    settings: Settings,
    allocated_keys: set[str] | None = None,
) -> dict[SymbolKey, SymbolVersionRow]:
    if allocated_keys is None:
        allocated_keys = set()
    wanted: dict[Language, dict[str, SymbolKind]] = {}
    key_to_stable: dict[SymbolKey, str] = {}
    for f, p, _ in parsed:
        language_symbols = wanted.setdefault(p.language, {})
        for sym in p.symbols:
            stable = f"{p.language.value}:{sym.kind.value}:{sym.qualified_name}"
            n = 2
            while stable in allocated_keys:  # duplicate FQN within one revision (e.g. erased overloads)
                stable = f"{p.language.value}:{sym.kind.value}:{sym.qualified_name}#{n}"
                n += 1
            allocated_keys.add(stable)
            language_symbols[stable] = sym.kind
            key_to_stable[(f.path, sym.local_id)] = stable

    store = SymbolStore(session)
    symbols = {}
    for language, language_symbols in wanted.items():
        symbols.update(store.get_or_create_symbols(repo_id, language.value, language_symbols))

    versions: dict[SymbolKey, SymbolVersionRow] = {}
    for f, p, source in parsed:
        lines = source.splitlines()
        for sym in p.symbols:
            key = (f.path, sym.local_id)
            text = None
            if sym.kind in _SOURCE_KINDS:
                text = "\n".join(lines[sym.location.start_line - 1 : sym.location.end_line])
                if len(text) > settings.max_symbol_source_chars:
                    text = text[: settings.max_symbol_source_chars]
            versions[key] = SymbolVersionRow(
                id=uuid.uuid4(),
                symbol_id=symbols[key_to_stable[key]].id,
                revision_id=rev_id,
                file_id=file_rows[f.path].id,
                name=sym.name,
                qualified_name=sym.qualified_name,
                signature=sym.signature,
                kind=sym.kind.value,
                visibility=sym.visibility,
                start_line=sym.location.start_line,
                end_line=sym.location.end_line,
                start_column=sym.location.start_column,
                end_column=sym.location.end_column,
                content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest() if text is not None else None,
                source_text=text,
                metadata_={
                    "modifiers": sym.modifiers,
                    "type_text": sym.type_text,
                    "parameter_types": sym.parameter_types,
                    "extends": sym.extends,
                    "implements": sym.implements,
                    **{k: v for k, v in sym.metadata.items() if k != "local_types"},
                },
            )
    for f, p, _ in parsed:
        for sym in p.symbols:
            if sym.parent_local_id:
                parent = versions.get((f.path, sym.parent_local_id))
                if parent is not None:
                    versions[(f.path, sym.local_id)].parent_symbol_version_id = parent.id
    SymbolStore(session).add_versions(versions.values())
    return versions


def _persist_references_and_edges(
    session: Session,
    rev_id: uuid.UUID,
    files: Iterable[tuple[ParsedFile, uuid.UUID, Iterable[ResolvedReference]]],
    versions: dict[SymbolKey, uuid.UUID],
    derived_edges: Iterable[DerivedEdge],
    resolver_name: str,
    resolver_version: str,
    monitor: ScanMonitor,
    total_files: int,
) -> dict[str, object]:
    ref_rows: list[dict[str, object]] = []
    edge_rows: list[dict[str, object]] = []
    references = ReferenceStore(session)
    edges = EdgeStore(session)
    by_type: Counter[str] = Counter()
    seen_derived_edges: set[tuple[uuid.UUID, uuid.UUID, EdgeType]] = set()
    reference_count = 0
    call_stats = {
        "call_sites": 0,
        "resolved_calls": 0,
        "ambiguous_calls": 0,
        "unresolved_calls": 0,
        "external_calls": 0,
    }

    def flush_batch() -> None:
        if ref_rows:
            references.insert_many(ref_rows)
            ref_rows.clear()
        if edge_rows:
            edges.insert_many(edge_rows)
            edge_rows.clear()

    def add_edge(
        src: uuid.UUID,
        dst: uuid.UUID,
        edge_type: EdgeType,
        status: ResolutionStatus,
        confidence: float | None,
        ref_id: uuid.UUID | None,
        meta: dict | None,
    ) -> None:
        if ref_id is None and edge_type != EdgeType.CONTAINS:
            sig = (src, dst, edge_type)
            if sig in seen_derived_edges:
                return
            seen_derived_edges.add(sig)
        edge_rows.append(
            {
                "revision_id": rev_id,
                "source_symbol_version_id": src,
                "target_symbol_version_id": dst,
                "edge_type": edge_type.value,
                "resolution_status": status.value,
                "confidence": confidence,
                "reference_id": ref_id,
                "metadata_": meta,
            }
        )
        by_type[edge_type.value] += 1
        if len(edge_rows) >= _GRAPH_BATCH_SIZE:
            flush_batch()

    monitor.emit("running", 0, total_files, "files prepared for persistence")
    for count, (p, file_id, resolved) in enumerate(files, 1):
        by_index = {r.reference_index: r for r in resolved}
        reference_count += len(p.references)
        top_level: dict[uuid.UUID, None] = {}
        for symbol in p.symbols:
            symbol_id = versions[(p.path, symbol.local_id)]
            if symbol.parent_local_id is None:
                top_level[symbol_id] = None
            elif (parent := versions.get((p.path, symbol.parent_local_id))) is not None:
                add_edge(parent, symbol_id, EdgeType.CONTAINS, ResolutionStatus.RESOLVED, 1.0, None, None)
        for i, ref in enumerate(p.references):
            res = by_index.get(i)
            status = res.status if res else ResolutionStatus.NOT_ATTEMPTED
            source_sv = versions.get((p.path, ref.source_local_id)) if ref.source_local_id else None
            target_sv = versions.get(res.target) if (res and res.target) else None
            evidence = dict(res.evidence) if res else {}
            if res and res.candidates:
                evidence["candidates"] = [str(versions[c]) for c in res.candidates if c in versions]
            ref_id = uuid.uuid4()
            ref_rows.append(
                {
                    "id": ref_id,
                    "revision_id": rev_id,
                    "file_id": file_id,
                    "source_symbol_version_id": source_sv,
                    "target_symbol_version_id": target_sv,
                    "reference_kind": ref.reference_kind.value,
                    "text": ref.text[:4000],
                    "resolution_status": status.value,
                    "confidence": res.confidence if res else None,
                    "start_line": ref.location.start_line,
                    "end_line": ref.location.end_line,
                    "start_column": ref.location.start_column,
                    "end_column": ref.location.end_column,
                    "resolver_name": resolver_name if res else None,
                    "resolver_version": resolver_version if res else None,
                    "evidence": {**evidence, "member": ref.member_name, "receiver": ref.receiver_text},
                }
            )
            if ref.reference_kind.value == "CALL":
                call_stats["call_sites"] += 1
                call_stats[_CALL_STAT_BY_STATUS.get(status, "unresolved_calls")] += 1
            if (
                target_sv is not None
                and res is not None
                and res.edge_type is not None
                and status is ResolutionStatus.RESOLVED
            ):
                if res.edge_type is EdgeType.IMPORTS:
                    for symbol_id in top_level:
                        add_edge(symbol_id, target_sv, EdgeType.IMPORTS, status, res.confidence, ref_id, None)
                elif source_sv is not None:
                    add_edge(source_sv, target_sv, res.edge_type, status, res.confidence, ref_id, None)
            if len(ref_rows) >= _GRAPH_BATCH_SIZE:
                flush_batch()
        monitor.emit("running", count, total_files, "files prepared for persistence")

    for d in derived_edges:
        src, dst = versions.get(d.source), versions.get(d.target)
        if src is not None and dst is not None:
            add_edge(src, dst, d.edge_type, ResolutionStatus.RESOLVED, d.confidence, None, dict(d.evidence))

    flush_batch()
    return {
        **call_stats,
        "references": reference_count,
        "edges": by_type.total(),
        "edges_by_type": dict(by_type),
    }
