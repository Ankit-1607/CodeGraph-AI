"""Run the LLM evaluation set against a scanned repository.

Usage:
    uv run python scripts/evaluate_llm.py --repository-id <uuid> [--revision-id <uuid>] [--json out.json]

Uses the provider configured in .env (set LLM_PROVIDER=fake for an offline dry run).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import uuid

from packages.core.config import get_settings
from packages.llm.evaluation.dataset import FIXTURE_CASES
from packages.llm.evaluation.runner import run_evaluation
from packages.llm.orchestration.query_service import QueryService
from packages.llm.providers.factory import build_provider
from packages.storage.database import get_session_factory
from packages.storage.repositories.core import RevisionStore


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repository-id", required=True, type=uuid.UUID)
    ap.add_argument("--revision-id", type=uuid.UUID, default=None)
    ap.add_argument("--json", default=None, help="write full report to this file")
    args = ap.parse_args()

    settings = get_settings()
    with get_session_factory()() as session:
        revision = RevisionStore(session).resolve(args.repository_id, args.revision_id)
        svc = QueryService(session, settings, build_provider(settings))
        report = asyncio.run(run_evaluation(svc, session, args.repository_id, revision.id, FIXTURE_CASES))
    for k, v in report.summary().items():
        print(f"{k}: {v}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(report.to_dict(), fh, indent=2, default=str)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
