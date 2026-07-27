"""Remote repository cloning with URL validation and constrained git invocation."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from packages.core.exceptions import IngestionError

_CLONE_TIMEOUT_SECONDS = 600
_ALLOWED_SCHEMES = {"https"}
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,200}$")


def validate_remote_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in _ALLOWED_SCHEMES:
        raise IngestionError("only https:// repository URLs are supported")
    if not parsed.hostname or parsed.username or parsed.password:
        raise IngestionError("repository URL must have a host and must not embed credentials")
    if parsed.hostname in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or parsed.hostname.endswith(".local"):
        raise IngestionError("repository URL host is not allowed")
    if url.startswith("-"):
        raise IngestionError("invalid repository URL")
    return url


def validate_branch(branch: str | None) -> str | None:
    if branch is None:
        return None
    if not _BRANCH_RE.match(branch) or ".." in branch or branch.startswith("-"):
        raise IngestionError("invalid branch name")
    return branch


def clone_repository(url: str, destination: Path, *, branch: str | None = None) -> Path:
    url = validate_remote_url(url)
    branch = validate_branch(branch)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise IngestionError(f"clone destination already exists: {destination.name}")
    argv = [
        "git",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "protocol.allow=never",
        "-c",
        "protocol.https.allow=always",
        "clone",
        "--depth",
        "1",
        "--single-branch",
        "--no-tags",
        "--recurse-submodules=no",
    ]
    if branch:
        argv += ["--branch", branch]
    argv += ["--", url, str(destination)]
    try:
        completed = subprocess.run(  # noqa: S603 - fixed argv, validated inputs, no shell
            argv,
            capture_output=True,
            text=True,
            timeout=_CLONE_TIMEOUT_SECONDS,
            check=False,
            env={"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "echo", "PATH": os.environ.get("PATH", "")},
        )
    except subprocess.TimeoutExpired as exc:
        raise IngestionError("git clone timed out") from exc
    except OSError as exc:
        raise IngestionError("git is not available") from exc
    if completed.returncode != 0:
        raise IngestionError(f"git clone failed (exit code {completed.returncode}); check repository access")
    return destination
