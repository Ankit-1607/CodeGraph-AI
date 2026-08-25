"""Scan events shared by the CLI and future progress consumers."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from time import perf_counter
from typing import Literal

from packages.core.enums import AnalysisStage

logger = logging.getLogger(__name__)

ProgressState = Literal["started", "running", "completed", "skipped", "failed"]


@dataclass(frozen=True)
class ScanProgress:
    stage: AnalysisStage
    state: ProgressState
    elapsed_seconds: float
    stage_seconds: float
    processed: int | None = None
    total: int | None = None
    unit: str | None = None
    detail: str | None = None
    file_path: str | None = None


class ScanMonitor:
    def __init__(self, callback: Callable[[ScanProgress], None] | None) -> None:
        self.callback = callback
        self.stage = AnalysisStage.DISCOVERY
        self.started = self.stage_started = self.last_update = perf_counter()
        self.timings: dict[str, float] = {}

    def begin(self, stage: AnalysisStage) -> None:
        self.stage = stage
        self.stage_started = self.last_update = perf_counter()
        self.emit("started")

    def emit(
        self,
        state: ProgressState,
        processed: int | None = None,
        total: int | None = None,
        unit: str | None = None,
        detail: str | None = None,
        file_path: str | None = None,
    ) -> None:
        now = perf_counter()
        if state == "running" and processed not in (0, total) and now - self.last_update < 1:
            return
        self.last_update = now
        stage_seconds = round(now - self.stage_started, 3)
        if state in {"completed", "skipped"}:
            self.timings[self.stage.value.lower()] = stage_seconds
        if self.callback is not None:
            try:
                self.callback(ScanProgress(
                    self.stage, state, round(now - self.started, 3), stage_seconds, processed, total, unit,
                    detail, file_path,
                ))
            except Exception as exc:  # A progress consumer must not change the scan outcome.
                logger.warning("scan.progress_consumer_failed", extra={"error_type": type(exc).__name__})
                self.callback = None
