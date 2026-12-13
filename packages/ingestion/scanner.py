from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Callable, Iterable, Iterator, Sequence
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


@dataclass(frozen=True)
class RefreshPaths:
    folders: frozenset[Path]
    files: frozenset[Path]

    def includes(self, path: Path) -> bool:
        return path in self.files or any(path.is_relative_to(folder) for folder in self.folders)

    def candidates(self, root: Path) -> Iterator[Path]:
        for folder in sorted(self.folders):
            yield from _walk(root / folder, frozenset())
        yield from (root / file for file in sorted(self.files))


def refresh_path(root: Path, raw: str, *, folder: bool = False) -> tuple[Path, bool]:
    parts = raw.replace("\\", "/").split("/")
    if any(
        not part or part.endswith((".", " ")) or ":" in part or "\0" in part or is_ignored_dir(part)
        for part in parts
    ):
        raise IngestionError("select repository-relative source files or folders; ignored paths are not allowed")
    relative = Path(*parts)
    if not folder and detect_language(relative.as_posix()) not in SUPPORTED_LANGUAGES:
        raise IngestionError("select a supported source file")
    path = root
    try:
        for idx, part in enumerate(parts):
            path /= part
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode) or path.is_junction():
                raise IngestionError("refresh paths cannot contain filesystem links")
            want_directory = folder or idx < len(parts) - 1
            if not (stat.S_ISDIR(mode) if want_directory else stat.S_ISREG(mode)):
                raise IngestionError("refresh path does not match the selected file or folder type")
    except FileNotFoundError:
        return relative, False
    except OSError as exc:
        raise IngestionError("could not inspect a selected path; check permissions and retry") from exc
    resolved = _assert_inside_root(root, path).relative_to(root)
    if any(is_ignored_dir(part) for part in resolved.parts):
        raise IngestionError("refresh paths cannot contain ignored paths")
    return resolved, True


def prepare_refresh(
    root: Path, selection: dict[str, list[str]], scope: Sequence[str], previous_paths: Iterable[str],
) -> tuple[RefreshPaths, RefreshPaths]:
    indexed = {Path(path) for path in previous_paths}
    allowed = tuple(Path(folder) for folder in scope)
    selected_folders: set[Path] = set()
    selected_files: set[Path] = set()
    existing_folders: set[Path] = set()
    existing_files: set[Path] = set()
    for key, selected, existing in (
        ("folders", selected_folders, existing_folders), ("files", selected_files, existing_files),
    ):
        for raw in selection.get(key, []):
            folder = key == "folders"
            path, exists = refresh_path(root, raw, folder=folder)
            if allowed and not any(path.is_relative_to(parent) for parent in allowed):
                raise IngestionError("refresh paths must be inside this index's original folder scope")
            if not exists and not (
                any(old.is_relative_to(path) for old in indexed) if folder else path in indexed
            ):
                raise IngestionError("a selected path does not exist and has no previously indexed source")
            selected.add(path)
            if exists:
                existing.add(path)
    if not (selected_folders or selected_files):
        raise IngestionError("select at least one source file or folder to refresh")
    roots = frozenset(path for path in existing_folders if not any(p in existing_folders for p in path.parents))
    files = frozenset(path for path in existing_files if not any(path.is_relative_to(p) for p in roots))
    return RefreshPaths(frozenset(selected_folders), frozenset(selected_files)), RefreshPaths(roots, files)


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
    candidates: Iterable[Path] | None = None,
) -> DiscoveryResult:
    """Walk `root` without following symlinks, keeping only supported, non-binary source files."""
    result = DiscoveryResult(root=root)
    if candidates is None:
        starts = [root / folder for folder in normalize_scope(root, folders, extra_ignored_dirs)] if folders else [root]
        candidates = (path for start in starts for path in _walk(start, extra_ignored_dirs))
    for abs_path in candidates:
        result.total_seen += 1
        rel = normalize_repo_path(str(abs_path.relative_to(root)))
        if on_file is not None and (result.total_seen == 1 or result.total_seen % 256 == 0):
            on_file(rel, result.total_seen)
        if len(result.files) >= max_files:
            result.skipped.append(SkippedFile(rel, "max_files_exceeded"))
            continue
        language = detect_language(rel)
        if language not in languages:
            result.skipped.append(SkippedFile(rel, "unsupported_language"))
            continue
        try:
            _assert_inside_root(root, abs_path)
        except UnsafePathError:
            result.skipped.append(SkippedFile(rel, "outside_root"))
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


def read_source(file: DiscoveredFile, *, verify_hash: bool = False) -> str:
    data = file.absolute_path.read_bytes()
    if verify_hash and hashlib.sha256(data).hexdigest() != file.content_hash:
        raise IngestionError("source files changed after discovery; stop edits and rerun the scan")
    return data.decode("utf-8", errors="replace")


def _walk(root: Path, extra_ignored: frozenset[str]) -> Iterator[Path]:
    pending = [root]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as children:
                entries = sorted(children, key=lambda entry: entry.name)
        except OSError as exc:
            raise IngestionError("cannot enumerate a repository directory; check access and retry") from exc
        directories: list[Path] = []
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                if not is_ignored_dir(entry.name, extra_ignored) and not entry.is_junction():
                    directories.append(Path(entry.path))
            else:
                yield Path(entry.path)
        pending.extend(reversed(directories))


def _assert_inside_root(root: Path, candidate: Path) -> Path:
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
    except (ValueError, OSError) as exc:
        raise UnsafePathError(f"path escapes repository root: {candidate}") from exc
    return resolved
