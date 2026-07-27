"""Application service for repository registration and scan execution."""

from __future__ import annotations

import logging
import os
import subprocess
import uuid
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from packages.core.config import Settings
from packages.core.enums import AnalysisStage
from packages.core.exceptions import IngestionError
from packages.ingestion.errors import scan_error
from packages.ingestion.pipeline import ScanSummary, scan_local_repository
from packages.ingestion.remote import clone_repository, validate_branch, validate_remote_url
from packages.ingestion.scanner import resolve_repository_root
from packages.storage.models.core import AnalysisRunRow, RepositoryRow
from packages.storage.repositories.core import AnalysisRunStore, RepositoryStore

logger = logging.getLogger(__name__)


def register_repository(
    session: Session,
    settings: Settings,
    *,
    name: str | None,
    url: str | None,
    branch: str | None,
    local_path: str | None,
) -> RepositoryRow:
    if bool(url) == bool(local_path):
        raise IngestionError("provide exactly one of `url` or `local_path`")
    store = RepositoryStore(session)
    if url:
        validate_remote_url(url)
        validate_branch(branch)
        return store.create(
            name or url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git"), remote_url=url, default_branch=branch
        )
    if not settings.allow_local_repository_paths:
        raise IngestionError("local repository paths are disabled (ALLOW_LOCAL_REPOSITORY_PATHS=false)")
    root = resolve_repository_root(local_path or "")
    existing = store.find_by_local_path(str(root))
    if existing is not None:
        return existing
    return store.create(name or root.name, local_path=str(root), default_branch=branch)


def queue_scan(session: Session, repository_id: uuid.UUID) -> AnalysisRunRow:
    RepositoryStore(session).lock(repository_id)
    runs = AnalysisRunStore(session)
    pending = runs.pending(repository_id)
    if pending is not None:
        raise IngestionError(f"repository already has a queued or running scan: {pending}")
    return runs.create(repository_id)


def execute_scan(
    run_id: uuid.UUID, *, session_factory: sessionmaker[Session], settings: Settings
) -> ScanSummary | None:
    """Runs in a background task/worker. Resolves the repository source, clones if remote."""
    with session_factory() as s:
        run = AnalysisRunStore(s).claim(run_id)
        if run is None:
            return None
        repo = RepositoryStore(s).get(run.repository_id)
        repo_id, remote_url, branch, local_path = repo.id, repo.remote_url, repo.default_branch, repo.local_path
        s.commit()
    try:
        if local_path:
            root = Path(local_path)
        else:
            root = _materialize_remote(repo_id, remote_url or "", branch, settings)
        return scan_local_repository(
            root, repository_id=repo_id, run_id=run_id, session_factory=session_factory, settings=settings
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
