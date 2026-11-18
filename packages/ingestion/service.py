"""Application service for repository registration and scan execution."""

from __future__ import annotations

import logging
import os
import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from packages.core.config import Settings
from packages.core.enums import AnalysisStage
from packages.core.exceptions import IngestionError
from packages.ingestion.errors import scan_error
from packages.ingestion.pipeline import ScanSummary, scan_local_repository
from packages.ingestion.progress import ScanProgress
from packages.ingestion.remote import clone_repository, validate_branch, validate_remote_url
from packages.ingestion.scanner import normalize_scope, resolve_repository_root
from packages.storage.models.core import AnalysisRunRow, RepositoryRow
from packages.storage.repositories.core import AnalysisRunStore, RepositoryStore, RevisionStore

logger = logging.getLogger(__name__)


def register_repository(
    session: Session,
    settings: Settings,
    *,
    name: str | None,
    url: str | None,
    branch: str | None,
    local_path: str | None,
    folders: tuple[str, ...] = (),
) -> RepositoryRow:
    if bool(url) == bool(local_path):
        raise IngestionError("provide exactly one of `url` or `local_path`")
    store = RepositoryStore(session)
    if url:
        if folders:
            raise IngestionError("folder selection requires a local checkout")
        validate_remote_url(url)
        validate_branch(branch)
        return store.create(
            name or url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git"), remote_url=url, default_branch=branch
        )
    root = local_checkout_root(settings, local_path or "")
    scope = normalize_scope(root, folders)
    existing = store.find_by_local_path(str(root), folders=scope)
    if existing is not None:
        return existing
    label = name or root.name
    if scope:
        suffix = ", ".join(scope)
        label = f"{label[:120]} [folders: {suffix[:117]}{'...' if len(suffix) > 117 else ''}]"
    return store.create(
        label, local_path=str(root), default_branch=branch,
        metadata={"scan_folders": list(scope)} if scope else None,
    )


def local_checkout_root(settings: Settings, path: str) -> Path:
    if not settings.allow_local_repository_paths:
        raise IngestionError("local repository paths are disabled; set ALLOW_LOCAL_REPOSITORY_PATHS=true")
    return resolve_repository_root(path)


def queue_scan(
    session: Session,
    repository_id: uuid.UUID,
    *,
    selection: dict[str, list[str]] | None = None,
    settings: Settings | None = None,
) -> AnalysisRunRow:
    repos = RepositoryStore(session)
    repos.lock(repository_id)
    runs = AnalysisRunStore(session)
    pending = runs.pending(repository_id)
    if pending is not None:
        raise IngestionError(f"repository already has a queued or running scan: {pending}")
    if selection is not None:
        if settings is None or not settings.allow_local_repository_paths or repos.get(repository_id).local_path is None:
            raise IngestionError("partial refreshes require a local checkout and ALLOW_LOCAL_REPOSITORY_PATHS=true")
        if RevisionStore(session).get_active(repository_id) is None:
            raise IngestionError("complete an initial scan before refreshing selected paths")
    return runs.create(repository_id, selection=selection)


def delete_index(session: Session, repository_id: uuid.UUID) -> None:
    repos = RepositoryStore(session)
    repos.lock(repository_id)
    if AnalysisRunStore(session).pending(repository_id) is not None:
        raise IngestionError("wait for the queued or running scan to finish before deleting the index")
    repos.delete_index(repository_id)


def execute_scan(
    run_id: uuid.UUID, *, session_factory: sessionmaker[Session], settings: Settings,
    on_progress: Callable[[ScanProgress], None] | None = None,
) -> ScanSummary | None:
    """Runs in a background task/worker. Resolves the repository source, clones if remote."""
    with session_factory() as s:
        run = AnalysisRunStore(s).claim(run_id)
        if run is None:
            return None
        repo = RepositoryStore(s).get(run.repository_id)
        repo_id, remote_url, branch, local_path = repo.id, repo.remote_url, repo.default_branch, repo.local_path
        partial = run.selection is not None
        s.commit()
    try:
        if partial and (not local_path or not settings.allow_local_repository_paths):
            raise IngestionError("partial refreshes require a local checkout and ALLOW_LOCAL_REPOSITORY_PATHS=true")
        if local_path:
            root = Path(local_path)
            if partial and resolve_repository_root(root) != root:
                raise IngestionError("the registered checkout path now points elsewhere; register the new path instead")
        else:
            root = _materialize_remote(repo_id, remote_url or "", branch, settings)
        return scan_local_repository(
            root, repository_id=repo_id, run_id=run_id, session_factory=session_factory, settings=settings,
            on_progress=on_progress,
        )
    except Exception as exc:  # noqa: BLE001 - recorded on the run, never raised into the task runner
        code, error = scan_error(AnalysisStage.DISCOVERY, exc)
        logger.error("scan.execution_failed", extra={"analysis_run_id": str(run_id), "error": error})
        with session_factory() as s:
            run = AnalysisRunStore(s).get(run_id)
            if run is not None:
                AnalysisRunStore(s).fail(run, code, error)
            s.commit()
        return None


def _materialize_remote(repo_id: uuid.UUID, url: str, branch: str | None, settings: Settings) -> Path:
    dest = (settings.repository_root / str(repo_id)).resolve()
    if dest.exists():
        _refresh_clone(dest, branch)
        return dest
    return clone_repository(url, dest, branch=branch)


def _refresh_clone(dest: Path, branch: str | None) -> None:
    env = {"GIT_TERMINAL_PROMPT": "0", "PATH": os.environ.get("PATH", "")}
    fetch = ["git", "-C", str(dest), "fetch", "--depth", "1", "origin", *([branch] if branch else [])]
    reset = ["git", "-C", str(dest), "reset", "--hard", "FETCH_HEAD"]
    for command, operation, timeout in ((fetch, "fetch", 600), (reset, "reset", 120)):
        result = subprocess.run(command, capture_output=True, timeout=timeout, check=False, env=env)  # noqa: S603
        if result.returncode != 0:
            raise IngestionError(f"remote {operation} failed (Git exit code {result.returncode})")
