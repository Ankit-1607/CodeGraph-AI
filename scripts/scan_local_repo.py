"""Scan a local repository and persist its analysis.

Usage:
    uv run python scripts/scan_local_repo.py ./sample-project [--name NAME] [--database-url URL]
"""

from __future__ import annotations

import argparse
import sys

from packages.core.config import get_settings
from packages.core.enums import AnalysisRunStatus, AnalysisStage
from packages.core.logging import configure_logging
from packages.ingestion.errors import scan_error
from packages.ingestion.pipeline import scan_local_repository
from packages.ingestion.progress import ScanProgress
from packages.storage.database import make_engine, make_session_factory
from packages.storage.models import Base


def show_progress(event: ScanProgress) -> None:
    counts = ""
    if event.processed is not None:
        total = f"/{event.total}" if event.total is not None else ""
        counts = f" - {event.processed}{total} {event.unit or ''}".rstrip()
    detail = f" - {event.detail}" if event.detail else ""
    print(
        f"[{event.elapsed_seconds:.1f}s] {event.stage} {event.state} ({event.stage_seconds:.1f}s){counts}{detail}",
        file=sys.stderr, flush=True,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Scan a local repository into CodeGraph AI.")
    ap.add_argument("path")
    ap.add_argument("--name", default=None)
    ap.add_argument("--database-url", default=None, help="override DATABASE_URL")
    ap.add_argument(
        "--create-schema",
        action="store_true",
        help="create tables directly (dev only; prefer `alembic upgrade head`)",
    )
    args = ap.parse_args()

    try:
        settings = get_settings()
        configure_logging(settings.log_level)
        engine = make_engine(args.database_url or settings.database_url)
        try:
            if args.create_schema:
                Base.metadata.create_all(engine)
            summary = scan_local_repository(
                args.path, name=args.name, session_factory=make_session_factory(engine), settings=settings,
                on_progress=show_progress,
            )
        finally:
            engine.dispose()
    except Exception as exc:
        _, error = scan_error(AnalysisStage.DISCOVERY, exc)
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(summary.format())
    return 0 if summary.status is AnalysisRunStatus.SUCCEEDED else 1


if __name__ == "__main__":
    sys.exit(main())
