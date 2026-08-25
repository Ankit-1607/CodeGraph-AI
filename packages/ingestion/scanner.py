from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from packages.core.enums import Language
from packages.core.exceptions import IngestionError, UnsafePathError
from packages.ingestion.filters import (
    SUPPORTED_LANGUAGES,
    detect_language,
    is_ignored_dir,
    looks_binary,
    normalize_repo_path,
)


@dataclass(frozen=True)
class DiscoveredFile:
    path: str  # repository-relative, `/` separated
    absolute_path: Path
    language: Language
    size_bytes: int
    content_hash: str  # sha256 hex of raw bytes


@dataclass(frozen=True)
class SkippedFile:
    path: str
    reason: str


@dataclass
class DiscoveryResult:
    root: Path
    files: list[DiscoveredFile] = field(default_factory=list)
    skipped: list[SkippedFile] = field(default_factory=list)
    total_seen: int = 0


def resolve_repository_root(path: str | os.PathLike[str]) -> Path:
    root = Path(path).expanduser().resolve(strict=False)
    if not root.exists():
        raise IngestionError(f"repository root does not exist: {root}")
    if not root.is_dir():
        raise IngestionError(f"repository root is not a directory: {root}")
    return root


def resolve_scope_folder(root: Path, folder: str, extra_ignored: frozenset[str] = frozenset()) -> Path:
    parts = folder.replace("\\", "/").split("/")
    if any(
        part in {"", ".", ".."} or ":" in part or "\0" in part or is_ignored_dir(part, extra_ignored)
        for part in parts
    ):
        raise IngestionError("select only visible, repository-relative folders")
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink() or path.is_junction() or not path.is_dir():
            raise IngestionError("a selected folder no longer exists or is a filesystem link")
    resolved = _assert_inside_root(root, path)
    relative = resolved.relative_to(root)
    if not relative.parts or any(is_ignored_dir(part, extra_ignored) for part in relative.parts):
        raise IngestionError("select only visible, repository-relative folders")
    return resolved


def normalize_scope(
    root: Path, folders: Sequence[str], extra_ignored: frozenset[str] = frozenset(),
) -> tuple[str, ...]:
    paths = {resolve_scope_folder(root, folder, extra_ignored).relative_to(root) for folder in folders}
    return tuple(sorted(path.as_posix() for path in paths if not any(parent in paths for parent in path.parents)))


def discover_files(
    root: Path,
    *,
    max_file_size_bytes: int,
    max_files: int,
    extra_ignored_dirs: frozenset[str] = frozenset(),
    languages: frozenset[Language] = SUPPORTED_LANGUAGES,
    folders: Sequence[str] = (),
    on_file: Callable[[str, int], None] | None = None,
) -> DiscoveryResult:
    """Walk `root` without following symlinks, keeping only supported, non-binary source files."""
    result = DiscoveryResult(root=root)
    starts = [root / folder for folder in normalize_scope(root, folders, extra_ignored_dirs)] if folders else [root]
    for abs_path in (path for start in starts for path in _walk(start, extra_ignored_dirs, strict=bool(folders))):
        result.total_seen += 1
        rel = normalize_repo_path(str(abs_path.relative_to(root)))
        if on_file is not None:
            on_file(rel, result.total_seen)
        if len(result.files) >= max_files:
            result.skipped.append(SkippedFile(rel, "max_files_exceeded"))
            continue
        try:
            _assert_inside_root(root, abs_path)
        except UnsafePathError:
            result.skipped.append(SkippedFile(rel, "outside_root"))
            continue
        language = detect_language(rel)
        if language not in languages:
            result.skipped.append(SkippedFile(rel, "unsupported_language"))
            continue
        try:
            size = abs_path.stat().st_size
        except OSError:
            result.skipped.append(SkippedFile(rel, "stat_failed"))
            continue
        if size > max_file_size_bytes:
            result.skipped.append(SkippedFile(rel, "too_large"))
            continue
        try:
            data = abs_path.read_bytes()
        except OSError:
            result.skipped.append(SkippedFile(rel, "read_failed"))
            continue
        if looks_binary(data[:8192]):
            result.skipped.append(SkippedFile(rel, "binary"))
            continue
        result.files.append(
            DiscoveredFile(
                path=rel,
                absolute_path=abs_path,
                language=language,
                size_bytes=size,
                content_hash=hashlib.sha256(data).hexdigest(),
            )
        )
    result.files.sort(key=lambda f: f.path)
    return result


def read_source(file: DiscoveredFile) -> str:
    return file.absolute_path.read_bytes().decode("utf-8", errors="replace")


def _walk(root: Path, extra_ignored: frozenset[str], *, strict: bool) -> Iterator[Path]:
    def fail(exc: OSError) -> None:
        raise IngestionError("could not walk the selected folders; check that they exist and are readable") from exc

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=fail if strict else None):
        dirnames[:] = sorted(
            d for d in dirnames if not is_ignored_dir(d, extra_ignored) and not _is_symlink(dirpath, d)
        )
        for filename in sorted(filenames):
            candidate = Path(dirpath) / filename
            if candidate.is_symlink():
                continue
            yield candidate


def _is_symlink(dirpath: str, name: str) -> bool:
    path = Path(dirpath) / name
    return path.is_symlink() or path.is_junction()


def _assert_inside_root(root: Path, candidate: Path) -> Path:
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
    except (ValueError, OSError) as exc:
        raise UnsafePathError(f"path escapes repository root: {candidate}") from exc
    return resolved
