"""Read-only Git metadata access via subprocess (never through a shell)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

_GIT_TIMEOUT_SECONDS = 15


@dataclass(frozen=True)
class GitInfo:
    commit_sha: str | None
    branch_name: str | None
    remote_url: str | None
    is_repository: bool


def _run_git(root: Path, *args: str) -> str | None:
    try:
        completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


def inspect_git(root: Path) -> GitInfo:
    inside = _run_git(root, "rev-parse", "--is-inside-work-tree")
    if inside != "true":
        return GitInfo(None, None, None, False)
    sha = _run_git(root, "rev-parse", "HEAD")
    branch = _run_git(root, "rev-parse", "--abbrev-ref", "HEAD")
    remote = _run_git(root, "remote", "get-url", "origin")
    return GitInfo(
        commit_sha=sha,
        branch_name=None if branch == "HEAD" else branch,
        remote_url=remote,
        is_repository=True,
    )
