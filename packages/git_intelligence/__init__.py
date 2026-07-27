"""Git intelligence: commit/file-change indexing, change frequency, churn, hotspots.

All facts come from `git log`; nothing here is inferred by a model.
"""

from __future__ import annotations

import hashlib
import subprocess
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from packages.ingestion.filters import normalize_repo_path
from packages.storage.models.analysis import FindingRow, GitCommitRow, GitFileChangeRow
from packages.storage.models.core import FileRow

_RS, _US = "\x1e", "\x1f"
_LOG_TIMEOUT = 120


@dataclass
class ParsedCommit:
    sha: str
    parents: list[str]
    author_name: str
    author_email: str
    committed_at: datetime
    subject: str
    changes: list[tuple[str, str | None, str, int, int]] = field(default_factory=list)  # path, old_path, type, +, -


def parse_git_log(output: str) -> list[ParsedCommit]:
    commits: list[ParsedCommit] = []
    for record in output.split(_RS):
        record = record.strip("\n")
        if not record.strip():
            continue
        header, _, body = record.partition("\n")
        parts = header.split(_US)
        if len(parts) < 6:
            continue
        sha, parents, name, email, date, subject = parts[:6]
        commit = ParsedCommit(
            sha=sha.strip(),
            parents=[p for p in parents.split() if p],
            author_name=name,
            author_email=email,
            committed_at=datetime.fromisoformat(date),
            subject=subject[:512],
        )
        for line in body.splitlines():
            cols = line.split("\t")
            if len(cols) != 3:
                continue
            added, deleted, path = cols
            ins = int(added) if added.isdigit() else 0
            dele = int(deleted) if deleted.isdigit() else 0
            old_path = None
            change_type = "MODIFIED"
            if "=>" in path:
                old_path, path = _parse_rename(path)
                change_type = "RENAMED"
            commit.changes.append((normalize_repo_path(path), old_path, change_type, ins, dele))
        commits.append(commit)
    return commits


def _parse_rename(spec: str) -> tuple[str, str]:
    # Formats: "a/{old => new}/c.java" or "old.java => new.java"
    if "{" in spec and "}" in spec:
        prefix, rest = spec.split("{", 1)
        inner, suffix = rest.split("}", 1)
        old, new = inner.split(" => ")
        return normalize_repo_path(prefix + old + suffix), prefix + new + suffix
    old, new = spec.split(" => ")
    return normalize_repo_path(old), new


def read_git_log(root: Path, *, max_commits: int) -> list[ParsedCommit]:
    argv = [
        "git",
        "-C",
        str(root),
        "log",
        f"--max-count={max_commits}",
        "--numstat",
        "--date=iso-strict",
        f"--format={_RS}%H{_US}%P{_US}%an{_US}%ae{_US}%aI{_US}%s",
    ]
    try:
        completed = subprocess.run(
            argv, capture_output=True, text=True, timeout=_LOG_TIMEOUT, check=False, encoding="utf-8", errors="replace"
        )  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return []
    if completed.returncode != 0:
        return []
    return parse_git_log(completed.stdout)


def index_history(
    session: Session, repository_id: uuid.UUID, root: Path, *, max_commits: int = 2000
) -> dict[str, object]:
    commits = read_git_log(root, max_commits=max_commits)
    if not commits:
        return {"git_commits_indexed": 0, "git_available": False}
    existing = set(
        session.scalars(select(GitCommitRow.commit_sha).where(GitCommitRow.repository_id == repository_id)).all()
    )
    new_rows = 0
    for c in commits:
        if c.sha in existing:
            continue
        row = GitCommitRow(
            repository_id=repository_id,
            commit_sha=c.sha,
            parent_shas=c.parents,
            author_name=c.author_name[:255],
            author_email_hash=hashlib.sha256(c.author_email.lower().encode("utf-8")).hexdigest(),
            committed_at=c.committed_at,
            message_subject=c.subject,
            files_changed=len(c.changes),
            insertions=sum(ch[3] for ch in c.changes),
            deletions=sum(ch[4] for ch in c.changes),
        )
        session.add(row)
        session.flush()
        session.add_all(
            GitFileChangeRow(
                repository_id=repository_id,
                commit_id=row.id,
                path=path,
                old_path=old,
                change_type=ctype,
                insertions=ins,
                deletions=dele,
            )
            for path, old, ctype, ins, dele in c.changes
        )
        new_rows += 1
    session.flush()
    return {"git_commits_indexed": new_rows, "git_commits_total": len(existing) + new_rows, "git_available": True}


@dataclass
class Hotspot:
    path: str
    change_count: int
    churn: int  # insertions + deletions
    last_changed_at: datetime | None
    authors: int
    complexity_findings: int = 0
    score: float = 0.0  # change_count * (1 + complexity_findings); documented heuristic


def hotspots(
    session: Session,
    repository_id: uuid.UUID,
    *,
    revision_id: uuid.UUID | None = None,
    since_days: int | None = None,
    limit: int = 20,
) -> list[Hotspot]:
    stmt = (
        select(
            GitFileChangeRow.path,
            func.count(GitFileChangeRow.id),
            func.sum(GitFileChangeRow.insertions + GitFileChangeRow.deletions),
            func.max(GitCommitRow.committed_at),
            func.count(func.distinct(GitCommitRow.author_email_hash)),
        )
        .join(GitCommitRow, GitCommitRow.id == GitFileChangeRow.commit_id)
        .where(GitFileChangeRow.repository_id == repository_id)
        .group_by(GitFileChangeRow.path)
    )
    if since_days is not None:
        stmt = stmt.where(GitCommitRow.committed_at >= datetime.now(UTC) - timedelta(days=since_days))
    rows = session.execute(stmt).all()
    current_paths: set[str] | None = None
    complexity: dict[str, int] = {}
    if revision_id is not None:
        current_paths = set(session.scalars(select(FileRow.path).where(FileRow.revision_id == revision_id)).all())
        for path, count in session.execute(
            select(FindingRow.file_path, func.count())
            .where(
                FindingRow.revision_id == revision_id,
                FindingRow.rule_id.in_(["HIGH_CYCLOMATIC_COMPLEXITY", "METHOD_TOO_LONG", "GOD_CLASS"]),
            )
            .group_by(FindingRow.file_path)
        ).all():
            complexity[path] = count
    result: list[Hotspot] = []
    for path, count, churn, last, authors in rows:
        if current_paths is not None and path not in current_paths:
            continue
        cf = complexity.get(path, 0)
        result.append(
            Hotspot(path, int(count), int(churn or 0), _aware(last), int(authors), cf, float(count) * (1 + cf))
        )
    result.sort(key=lambda h: (-h.score, -h.churn, h.path))
    return result[:limit]


def history_for_path(
    session: Session, repository_id: uuid.UUID, path: str, *, limit: int = 50
) -> list[tuple[GitCommitRow, GitFileChangeRow]]:
    stmt = (
        select(GitCommitRow, GitFileChangeRow)
        .join(GitFileChangeRow, GitFileChangeRow.commit_id == GitCommitRow.id)
        .where(
            GitFileChangeRow.repository_id == repository_id,
            (GitFileChangeRow.path == path) | (GitFileChangeRow.old_path == path),
        )
        .order_by(GitCommitRow.committed_at.desc())
        .limit(limit)
    )
    return [(c, ch) for c, ch in session.execute(stmt).all()]


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value if value.tzinfo else value.replace(tzinfo=UTC)
