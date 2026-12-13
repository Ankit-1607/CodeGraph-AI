from __future__ import annotations

import uuid
from pathlib import Path
from threading import Lock

from fastapi import APIRouter, BackgroundTasks, status
from sqlalchemy.orm import Session, sessionmaker

from apps.api.dependencies import SessionDep, SettingsDep
from apps.api.schemas import (
    AnalysisRunOut,
    CheckoutFolderPage,
    CheckoutFolders,
    FolderLocation,
    PartialRefresh,
    RepositoryCreate,
    RepositoryOut,
    RevisionOut,
    ScanProgressOut,
    ScanQueued,
)
from packages.core.config import Settings
from packages.core.enums import AnalysisRunStatus, AnalysisStage
from packages.core.exceptions import IngestionError, NotFoundError
from packages.ingestion.filters import is_ignored_dir
from packages.ingestion.progress import ScanProgress
from packages.ingestion.scanner import resolve_scope_folder
from packages.ingestion.service import delete_index, execute_scan, local_checkout_root, queue_scan, register_repository
from packages.storage.database import get_session_factory
from packages.storage.models.core import AnalysisRunRow, RepositoryRow, RevisionRow
from packages.storage.repositories.core import AnalysisRunStore, RepositoryStore, RevisionStore

router = APIRouter(tags=["repositories"])
_live: dict[uuid.UUID, ScanProgress] = {}
_live_lock = Lock()


def _repo_out(repo: RepositoryRow, active: RevisionRow | None) -> RepositoryOut:
    return RepositoryOut(
        repository_id=repo.id,
        name=repo.name,
        remote_url=repo.remote_url,
        default_branch=repo.default_branch,
        active_revision_id=active.id if active else None,
        is_local=repo.local_path is not None,
        scan_folders=(repo.metadata_ or {}).get("scan_folders", []),
        created_at=repo.created_at,
    )


def _rev_out(rev: RevisionRow) -> RevisionOut:
    return RevisionOut(
        revision_id=rev.id,
        repository_id=rev.repository_id,
        commit_sha=rev.commit_sha,
        branch_name=rev.branch_name,
        state=rev.state,
        created_at=rev.created_at,
        completed_at=rev.completed_at,
        analysis_run_id=rev.analysis_run_id,
    )


def _run_out(run: AnalysisRunRow) -> AnalysisRunOut:
    with _live_lock:
        event = _live.get(run.id) if run.status == AnalysisRunStatus.RUNNING else None
    progress = None
    if event:
        remaining = None
        if (
            event.stage == AnalysisStage.PARSING and event.stage_seconds >= 3
            and event.processed and event.processed >= 5 and event.total and event.total > event.processed
        ):
            remaining = event.stage_seconds * (event.total - event.processed) / event.processed
        progress = ScanProgressOut(
            elapsed_seconds=event.elapsed_seconds, processed=event.processed, total=event.total,
            unit=event.unit, file_path=event.file_path, detail=event.detail, stage_remaining_seconds=remaining,
        )
    return AnalysisRunOut(
        analysis_run_id=run.id,
        repository_id=run.repository_id,
        revision_id=run.revision_id,
        status=run.status,
        stage=event.stage if event else run.stage,
        started_at=run.started_at,
        completed_at=run.completed_at,
        error_code=run.error_code,
        error_message=run.error_message,
        stats=run.stats,
        progress=progress,
    )


@router.post("/repositories/local-folders", response_model=CheckoutFolderPage)
def browse_checkout_folders(body: CheckoutFolders, settings: SettingsDep) -> CheckoutFolderPage:
    return _folder_page(local_checkout_root(settings, body.local_path), body)


@router.post("/repositories/{repository_id}/local-folders", response_model=CheckoutFolderPage)
def browse_registered_folders(
    repository_id: uuid.UUID, body: FolderLocation, session: SessionDep, settings: SettingsDep,
) -> CheckoutFolderPage:
    repo = RepositoryStore(session).get(repository_id)
    if repo.local_path is None:
        raise IngestionError("folder browsing requires a local checkout")
    root = local_checkout_root(settings, repo.local_path)
    if root != Path(repo.local_path):
        raise IngestionError("the registered checkout path now points elsewhere; register the new path instead")
    return _folder_page(root, body)


def _folder_page(root: Path, body: FolderLocation) -> CheckoutFolderPage:
    parent = resolve_scope_folder(root, body.folder) if body.folder else root
    try:
        folders = sorted(
            child.relative_to(root).as_posix() for child in parent.iterdir()
            if not is_ignored_dir(child.name) and not child.is_symlink() and not child.is_junction()
            and child.is_dir()
        )
    except OSError as exc:
        raise IngestionError("could not list the checkout folder; check its permissions and retry") from exc
    end = body.offset + 100
    return CheckoutFolderPage(folders=folders[body.offset:end], next_offset=end if end < len(folders) else None)


@router.post("/repositories", response_model=RepositoryOut, status_code=status.HTTP_201_CREATED)
def create_repository(body: RepositoryCreate, session: SessionDep, settings: SettingsDep) -> RepositoryOut:
    repo = register_repository(
        session, settings, name=body.name, url=body.url, branch=body.branch, local_path=body.local_path,
        folders=tuple(body.folders),
    )
    session.commit()
    return _repo_out(repo, RevisionStore(session).get_active(repo.id))


@router.get("/repositories", response_model=list[RepositoryOut])
def list_repositories(session: SessionDep, limit: int = 100, offset: int = 0) -> list[RepositoryOut]:
    revisions = RevisionStore(session)
    return [
        _repo_out(r, revisions.get_active(r.id))
        for r in RepositoryStore(session).list(limit=min(limit, 500), offset=offset)
    ]


@router.get("/repositories/{repository_id}", response_model=RepositoryOut)
def get_repository(repository_id: uuid.UUID, session: SessionDep) -> RepositoryOut:
    repo = RepositoryStore(session).get(repository_id)
    return _repo_out(repo, RevisionStore(session).get_active(repo.id))


@router.delete("/repositories/{repository_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_repository_index(repository_id: uuid.UUID, session: SessionDep) -> None:
    delete_index(session, repository_id)
    session.commit()


@router.get("/repositories/{repository_id}/revisions", response_model=list[RevisionOut])
def list_revisions(repository_id: uuid.UUID, session: SessionDep, limit: int = 50) -> list[RevisionOut]:
    RepositoryStore(session).get(repository_id)
    return [_rev_out(r) for r in RevisionStore(session).list(repository_id, limit=min(limit, 200))]


@router.post("/repositories/{repository_id}/scans", response_model=ScanQueued, status_code=status.HTTP_202_ACCEPTED)
def request_scan(
    repository_id: uuid.UUID, session: SessionDep, settings: SettingsDep, background: BackgroundTasks,
    body: PartialRefresh | None = None,
) -> ScanQueued:
    if body is not None and not (body.files or body.folders):
        # Preserve clients that send an empty JSON object for an ordinary full scan.
        if body.model_fields_set:
            raise IngestionError("select at least one source file or folder to refresh")
        body = None
    run = queue_scan(
        session, repository_id, selection=body.model_dump() if body is not None else None, settings=settings,
    )
    session.commit()
    if settings.scan_executor == "celery":
        try:
            from apps.worker.celery_app import run_scan

            run_scan.delay(str(run.id))
        except Exception as exc:
            runs = AnalysisRunStore(session)
            undispatched = runs.claim(run.id)
            if undispatched is not None:
                runs.fail(undispatched, type(exc).__name__, "could not dispatch the scan to the worker")
            session.commit()
            raise
    else:
        # Interim executor until a worker is deployed (ADR-0005); same code path either way.
        background.add_task(_execute_with_progress, run.id, _factory_for(session), settings)
    return ScanQueued(analysis_run_id=run.id)


@router.get("/repositories/{repository_id}/analysis-runs", response_model=list[AnalysisRunOut])
def list_runs(repository_id: uuid.UUID, session: SessionDep, limit: int = 50) -> list[AnalysisRunOut]:
    RepositoryStore(session).get(repository_id)
    return [_run_out(r) for r in AnalysisRunStore(session).list(repository_id, limit=min(limit, 200))]


@router.get("/analysis-runs/{analysis_run_id}", response_model=AnalysisRunOut)
def get_run(analysis_run_id: uuid.UUID, session: SessionDep) -> AnalysisRunOut:
    run = AnalysisRunStore(session).get(analysis_run_id)
    if run is None:
        raise NotFoundError(f"analysis run {analysis_run_id} not found")
    return _run_out(run)


def _execute_with_progress(run_id: uuid.UUID, factory: sessionmaker[Session], settings: Settings) -> None:
    def update(event: ScanProgress) -> None:
        with _live_lock:
            _live[run_id] = event

    try:
        execute_scan(run_id, session_factory=factory, settings=settings, on_progress=update)
    finally:
        with _live_lock:
            _live.pop(run_id, None)


def _factory_for(session: Session) -> sessionmaker[Session]:
    """Reuse the session's bind so background work hits the same database (incl. test overrides)."""
    bind = session.get_bind()
    return (
        sessionmaker(bind=bind, expire_on_commit=False, autoflush=False) if bind is not None else get_session_factory()
    )
