from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, status

from apps.api.dependencies import SessionDep, SettingsDep
from apps.api.schemas import (
    AnalysisRunOut,
    RepositoryCreate,
    RepositoryOut,
    RevisionOut,
    ScanQueued,
)
from packages.core.exceptions import NotFoundError
from packages.ingestion.service import execute_scan, queue_scan, register_repository
from packages.storage.database import get_session_factory
from packages.storage.models.core import AnalysisRunRow, RepositoryRow, RevisionRow
from packages.storage.repositories.core import AnalysisRunStore, RepositoryStore, RevisionStore

router = APIRouter(tags=["repositories"])


def _repo_out(repo: RepositoryRow, active: RevisionRow | None) -> RepositoryOut:
    return RepositoryOut(
        repository_id=repo.id,
        name=repo.name,
        remote_url=repo.remote_url,
        default_branch=repo.default_branch,
        active_revision_id=active.id if active else None,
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
    return AnalysisRunOut(
        analysis_run_id=run.id,
        repository_id=run.repository_id,
        revision_id=run.revision_id,
        status=run.status,
        stage=run.stage,
        started_at=run.started_at,
        completed_at=run.completed_at,
        error_code=run.error_code,
        error_message=run.error_message,
        stats=run.stats,
    )


@router.post("/repositories", response_model=RepositoryOut, status_code=status.HTTP_201_CREATED)
def create_repository(body: RepositoryCreate, session: SessionDep, settings: SettingsDep) -> RepositoryOut:
    repo = register_repository(
        session, settings, name=body.name, url=body.url, branch=body.branch, local_path=body.local_path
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


@router.get("/repositories/{repository_id}/revisions", response_model=list[RevisionOut])
def list_revisions(repository_id: uuid.UUID, session: SessionDep, limit: int = 50) -> list[RevisionOut]:
    RepositoryStore(session).get(repository_id)
    return [_rev_out(r) for r in RevisionStore(session).list(repository_id, limit=min(limit, 200))]


@router.post("/repositories/{repository_id}/scans", response_model=ScanQueued, status_code=status.HTTP_202_ACCEPTED)
def request_scan(
    repository_id: uuid.UUID, session: SessionDep, settings: SettingsDep, background: BackgroundTasks
) -> ScanQueued:
    run = queue_scan(session, repository_id)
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
        background.add_task(execute_scan, run.id, session_factory=_factory_for(session), settings=settings)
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


def _factory_for(session):  # noqa: ANN001, ANN202
    """Reuse the session's bind so background work hits the same database (incl. test overrides)."""
    from sqlalchemy.orm import sessionmaker

    bind = session.get_bind()
    return (
        sessionmaker(bind=bind, expire_on_commit=False, autoflush=False) if bind is not None else get_session_factory()
    )
