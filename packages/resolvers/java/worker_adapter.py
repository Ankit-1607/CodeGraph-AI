"""Bounded JSON adapter for the optional JavaParser Symbol Solver worker."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from packages.core.enums import ReferenceKind, ResolutionStatus
from packages.core.models.ccim import ParsedFile
from packages.resolvers.base import ResolvedReference

logger = logging.getLogger(__name__)
PROTOCOL_VERSION = 1
_IDENTIFIER = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")


class JavaResolverError(RuntimeError):
    """The worker could not produce a valid semantic-resolution response."""


class JavaResolverUnavailableError(JavaResolverError):
    """The worker jar or Java runtime is unavailable."""


class WorkerResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str
    reference_index: int = Field(ge=0)
    status: ResolutionStatus
    confidence: float | None = Field(default=None, ge=0, le=1)
    owner_qualified_name: str | None = None
    member_name: str | None = None
    parameter_types: list[str] = Field(default_factory=list)
    evidence: dict[str, object] = Field(default_factory=dict)


class WorkerResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    protocol_version: int
    worker_version: str
    status: Literal["OK", "ERROR"]
    results: list[WorkerResult] = Field(default_factory=list)
    error_code: str | None = None
    message: str | None = None


class JavaParserWorker:
    def __init__(
        self,
        jar_path: Path,
        *,
        timeout_seconds: float = 120.0,
        max_files: int = 5_000,
        max_source_bytes: int = 134_217_728,
    ) -> None:
        self.jar_path = jar_path.expanduser().resolve()
        self.timeout_seconds = timeout_seconds
        self.max_files = max_files
        self.max_source_bytes = max_source_bytes

    def resolve(self, files: list[ParsedFile], sources: dict[str, str]) -> list[ResolvedReference]:
        if not self.jar_path.is_file():
            raise JavaResolverUnavailableError(f"JavaParser resolver jar not found: {self.jar_path}")
        java = shutil.which("java")
        if java is None:
            raise JavaResolverUnavailableError("Java runtime was not found on PATH")

        with tempfile.TemporaryDirectory(prefix="codegraph-java-resolver-") as temp_dir:
            source_root = Path(temp_dir, "src").resolve()
            source_root.mkdir()
            request_files: list[dict[str, object]] = []
            occupied: set[str] = set()
            source_bytes = 0
            for parsed in files:
                if parsed.language.value != "JAVA":
                    continue
                source = sources.get(parsed.path)
                if source is None:
                    continue
                source_bytes += len(source.encode("utf-8"))
                if len(request_files) >= self.max_files or source_bytes > self.max_source_bytes:
                    raise JavaResolverError("Java semantic worker input exceeds configured limits")
                refs = [
                    {
                        "reference_index": index,
                        "reference_kind": ref.reference_kind.value,
                        "start_line": ref.location.start_line,
                        "start_column": ref.location.start_column,
                        "member_name": ref.member_name,
                        "argument_count": ref.argument_count,
                        "constructor": bool(ref.metadata.get("constructor")),
                    }
                    for index, ref in enumerate(parsed.references)
                    if ref.reference_kind is ReferenceKind.CALL
                ]
                staged = self._stage_path(parsed)
                staged_key = staged.as_posix()
                if staged_key in occupied:
                    raise JavaResolverError("duplicate package-relative Java source path")
                occupied.add(staged_key)
                target = (source_root / Path(*staged.parts)).resolve()
                if not target.is_relative_to(source_root):
                    raise JavaResolverError("staged Java path escaped temporary source root")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(source, encoding="utf-8", newline="")
                request_files.append({"file_path": parsed.path, "staged_path": staged_key, "references": refs})

            if not request_files:
                return []
            request = {
                "protocol_version": PROTOCOL_VERSION,
                "source_root": str(source_root),
                "files": request_files,
            }
            result = self._invoke(java, request)
            if result.protocol_version != PROTOCOL_VERSION:
                raise JavaResolverError("Java semantic worker protocol version mismatch")
            if result.status != "OK":
                raise JavaResolverError(f"Java semantic worker failed ({result.error_code or 'unknown'})")
            return [
                ResolvedReference(
                    file_path=item.file_path,
                    reference_index=item.reference_index,
                    status=item.status,
                    confidence=item.confidence,
                    evidence={
                        **item.evidence,
                        "worker_version": result.worker_version,
                        "worker_target_owner": item.owner_qualified_name,
                        "worker_member_name": item.member_name,
                        "worker_parameter_types": item.parameter_types,
                    },
                )
                for item in result.results
            ]

    def _invoke(self, java: str, request: dict[str, object]) -> WorkerResponse:
        try:
            completed = subprocess.run(
                [java, "-Xms64m", "-Xmx1g", "-jar", str(self.jar_path)],
                input=json.dumps(request, separators=(",", ":")),
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
                shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise JavaResolverError("Java semantic worker timed out") from exc
        except OSError as exc:
            raise JavaResolverUnavailableError("Java semantic worker could not be started") from exc
        if completed.returncode != 0:
            logger.warning("java_resolver.worker_exit", extra={"exit_code": completed.returncode})
            raise JavaResolverError(f"Java semantic worker exited with status {completed.returncode}")
        try:
            response = WorkerResponse.model_validate_json(completed.stdout)
        except (ValidationError, ValueError) as exc:
            raise JavaResolverError("Java semantic worker returned an invalid response") from exc
        if response.status == "ERROR":
            raise JavaResolverError(f"Java semantic worker failed ({response.error_code or 'unknown'})")
        return response

    @staticmethod
    def _stage_path(parsed: ParsedFile) -> PurePosixPath:
        path = PurePosixPath(parsed.path)
        filename = path.name
        if not filename.endswith(".java") or filename in {".", ".."}:
            digest = hashlib.sha256(parsed.path.encode("utf-8")).hexdigest()[:12]
            filename = f"Source_{digest}.java"
        package_parts = (parsed.package or "").split(".") if parsed.package else []
        if any(not _IDENTIFIER.fullmatch(part) for part in package_parts):
            digest = hashlib.sha256(parsed.path.encode("utf-8")).hexdigest()[:12]
            package_parts = ["_unresolved", digest]
        return PurePosixPath(*package_parts, filename)
