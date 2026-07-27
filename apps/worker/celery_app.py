"""Celery application (optional). Install with `uv sync --group worker`; enable with SCAN_EXECUTOR=celery.

The task body reuses `packages.ingestion.service.execute_scan`, so API BackgroundTasks and the
worker run identical code.
"""

from __future__ import annotations

import uuid

from packages.core.config import get_settings
from packages.core.logging import configure_logging

try:
    from celery import Celery
except ImportError as exc:  # pragma: no cover - optional dependency
    raise RuntimeError("celery is not installed; run `uv sync --group worker`") from exc

settings = get_settings()
configure_logging(settings.log_level)

celery_app = Celery("codegraph", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_time_limit=3600,
    task_soft_time_limit=3300,
    broker_connection_retry_on_startup=True,
)


@celery_app.task(name="codegraph.run_scan", bind=True, max_retries=0)
def run_scan(self, analysis_run_id: str) -> dict | None:  # noqa: ANN001
    from packages.ingestion.service import execute_scan
    from packages.storage.database import get_session_factory

    summary = execute_scan(uuid.UUID(analysis_run_id), session_factory=get_session_factory(), settings=settings)
    return None if summary is None else {"status": summary.status, "revision_id": str(summary.revision_id)}
