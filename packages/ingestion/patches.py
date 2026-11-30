"""Apply an approved text-only patch to unchanged files from the active index."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import uuid
from pathlib import Path

from sqlalchemy.orm import Session

from packages.core.config import Settings
from packages.core.exceptions import IngestionError
from packages.ingestion.scanner import refresh_path
from packages.ingestion.service import local_checkout_root
from packages.storage.repositories.core import AnalysisRunStore, FileStore, RepositoryStore, RevisionStore

_OLD = re.compile(r"--- a/([\w./-]+\.java)", re.ASCII)
_HUNK = re.compile(r"@@ -[0-9]{1,9}(?:,([0-9]{1,9}))? \+[0-9]{1,9}(?:,([0-9]{1,9}))? @@(?: .*)?")


def patch_paths(diff: str) -> list[str]:
    if "\r" in diff or "\0" in diff or not diff.endswith("\n"):
        raise IngestionError("Use a unified text diff ending with a newline.")
    lines = iter(diff[:-1].split("\n"))
    line = next(lines, None)
    paths: list[str] = []
    while line is not None:
        match = _OLD.fullmatch(line)
        if not match:
            raise IngestionError("Only unified diffs that edit existing Java files are supported.")
        path = match[1]
        if (
            len(paths) >= 3 or path.casefold() in {p.casefold() for p in paths}
            or any(part in {"", ".", ".."} or part.endswith(".") for part in path.split("/"))
            or next(lines, None) != f"+++ b/{path}"
        ):
            raise IngestionError("Use at most three distinct existing Java files, with no renames or unsafe paths.")
        paths.append(path)
        line = next(lines, None)
        changed = False
        while line is not None and (hunk := _HUNK.fullmatch(line)):
            old, new = (int(value or "1") for value in hunk.groups())
            while old or new:
                row = next(lines, "")
                tag = row[:1]
                if tag not in {" ", "-", "+"}:
                    raise IngestionError("A hunk is incomplete. Check its line counts and prefixes.")
                old -= tag != "+"
                new -= tag != "-"
                if old < 0 or new < 0:
                    raise IngestionError("A hunk has incorrect line counts.")
                changed |= tag != " "
            line = next(lines, None)
        if not changed:
            raise IngestionError("Every file in the patch must have at least one changed line.")
    if not paths:
        raise IngestionError("The patch is empty.")
    return paths


def _git(root: Path, *args: str, data: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-c", "apply.ignoreWhitespace=no", *args], cwd=root, input=data,
            capture_output=True, check=False, timeout=10,
            env={key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")},
        )
    except (OSError, subprocess.TimeoutExpired):
        raise IngestionError("Git could not finish. Inspect the checkout before retrying.") from None


def apply_reviewed_diff(
    session: Session, settings: Settings, repository_id: uuid.UUID, revision_id: uuid.UUID, diff: str,
) -> list[str]:
    paths = patch_paths(diff)
    repos = RepositoryStore(session)
    repos.lock(repository_id)
    repo = repos.get(repository_id)
    active = RevisionStore(session).get_active(repository_id)
    if active is None or active.id != revision_id:
        raise IngestionError("The active snapshot changed. Generate and review a new diff.")
    if AnalysisRunStore(session).pending(repository_id) is not None:
        raise IngestionError("Wait for the current scan to finish before applying a diff.")
    if repo.local_path is None:
        raise IngestionError("The indexed repository does not have a local checkout.")
    root = local_checkout_root(settings, repo.local_path)
    top = _git(root, "rev-parse", "--show-toplevel")
    git_root = Path(os.fsdecode(top.stdout.rstrip(b"\r\n")))
    if top.returncode or root != Path(repo.local_path) or git_root.resolve() != root:
        raise IngestionError("Patch application requires the original local Git checkout root.")

    files = FileStore(session)
    for path in paths:
        record = files.get_by_path(revision_id, path)
        relative, exists = refresh_path(root, path)
        if record is None or not exists:
            raise IngestionError(f"{path} is not an existing file in the active index.")
        attrs = _git(root, "check-attr", "-z", "filter", "working-tree-encoding", "--", path)
        if attrs.returncode or attrs.stdout.split(b"\0")[2::3] != [b"unspecified", b"unspecified"]:
            raise IngestionError(f"{path} uses unsupported Git filters or encoding attributes.")
        stage = _git(root, "ls-files", "--stage", "-z", "--", path)
        expected = rb"100(?:644|755) [0-9a-f]+ 0\t" + re.escape(path.encode()) + b"\0"
        if stage.returncode or not re.fullmatch(expected, stage.stdout):
            raise IngestionError(f"{path} is not a tracked regular file.")
        if _git(root, "diff", "--cached", "--quiet", "--no-ext-diff", "--no-textconv", "HEAD", "--", path).returncode:
            raise IngestionError(f"{path} has staged changes. Leave the file clean before applying a diff.")
        blob = _git(root, "cat-file", "blob", f":{path}")
        target = root / relative
        try:
            with target.open("rb") as file:
                current = file.read(record.size_bytes + 1)
        except OSError:
            raise IngestionError(f"{path} could not be read. Check checkout permissions.") from None
        if (
            hashlib.sha256(current).hexdigest() != record.content_hash
            or blob.returncode or blob.stdout.replace(b"\r\n", b"\n") != current.replace(b"\r\n", b"\n")
        ):
            raise IngestionError(f"{path} is dirty or no longer matches the indexed snapshot.")

    data = diff.encode("utf-8")
    if _git(root, "apply", "--check", "--whitespace=nowarn", "-", data=data).returncode:
        raise IngestionError("The reviewed diff does not apply cleanly. Check context and line counts.")
    if _git(root, "apply", "--whitespace=nowarn", "-", data=data).returncode:
        raise IngestionError("Git could not apply the diff. Inspect the checkout before retrying.")
    return paths
