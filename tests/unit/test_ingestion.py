from __future__ import annotations

import os
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import Mock

import pytest

from packages.core.enums import Language
from packages.core.exceptions import IngestionError
from packages.ingestion.filters import detect_language, normalize_repo_path
from packages.ingestion.remote import validate_branch, validate_remote_url
from packages.ingestion.scanner import discover_files, resolve_repository_root
from packages.ingestion.service import _refresh_clone
from tests.conftest import FIXTURE_REPO


@pytest.mark.parametrize(("exit_codes", "operation"), [([1], "fetch"), ([0, 2], "reset")])
def test_remote_refresh_propagates_git_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, exit_codes: list[int], operation: str
) -> None:
    run = Mock(side_effect=[CompletedProcess([], code) for code in exit_codes])
    monkeypatch.setattr("packages.ingestion.service.subprocess.run", run)
    with pytest.raises(IngestionError, match=f"remote {operation} failed"):
        _refresh_clone(tmp_path, "main")
    assert run.call_count == len(exit_codes)


def test_discovery_respects_ignores_and_language() -> None:
    result = discover_files(FIXTURE_REPO, max_file_size_bytes=1_000_000, max_files=1000)
    paths = [f.path for f in result.files]
    assert len(paths) == 10
    assert all(p.startswith(("src/main/java/", "src/test/java/")) and p.endswith(".java") for p in paths)
    assert paths == sorted(paths)
    assert not any("target/" in p for p in paths)
    assert {s.reason for s in result.skipped} == {"unsupported_language"}
    assert all(len(f.content_hash) == 64 for f in result.files)


def test_discovery_limits(tmp_path: Path) -> None:
    (tmp_path / "A.java").write_text("class A {}")
    (tmp_path / "B.java").write_text("class B {}" * 100)
    (tmp_path / "bin.java").write_bytes(b"\x00\x01binary")
    result = discover_files(tmp_path, max_file_size_bytes=50, max_files=1)
    assert [f.path for f in result.files] == ["A.java"]
    reasons = {s.path: s.reason for s in result.skipped}
    assert reasons["B.java"] == "max_files_exceeded" or reasons["B.java"] == "too_large"
    assert "bin.java" in reasons


def test_discovery_only_resolves_paths_for_supported_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from packages.ingestion import scanner

    (tmp_path / "Keep.java").write_text("class Keep {}", encoding="utf-8")
    for i in range(255):
        (tmp_path / f"skip-{i}.txt").touch()
    guard = Mock(wraps=scanner._assert_inside_root)
    monkeypatch.setattr(scanner, "_assert_inside_root", guard)
    progress: list[int] = []
    result = discover_files(
        tmp_path, max_file_size_bytes=1000, max_files=1000, on_file=lambda _, count: progress.append(count),
    )
    assert [f.path for f in result.files] == ["Keep.java"]
    assert len(result.skipped) == 255 and {f.reason for f in result.skipped} == {"unsupported_language"}
    guard.assert_called_once_with(tmp_path, tmp_path / "Keep.java")
    assert progress == [1, 256]


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_symlinks_are_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "Secret.java").write_text("class Secret {}")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "link").symlink_to(outside, target_is_directory=True)
    (repo / "Ok.java").write_text("class Ok {}")
    result = discover_files(repo, max_file_size_bytes=10_000, max_files=100)
    assert [f.path for f in result.files] == ["Ok.java"]


def test_root_validation(tmp_path: Path) -> None:
    with pytest.raises(IngestionError):
        resolve_repository_root(tmp_path / "missing")
    f = tmp_path / "f.txt"
    f.write_text("x")
    with pytest.raises(IngestionError):
        resolve_repository_root(f)


def test_language_detection_and_path_normalization() -> None:
    assert detect_language("a/b/C.java") is Language.JAVA
    assert detect_language("x.PY") is Language.PYTHON
    assert detect_language("README.md") is Language.UNKNOWN
    assert normalize_repo_path(".\\src\\Main.java") == "src/Main.java"


def test_remote_url_validation() -> None:
    assert validate_remote_url("https://github.com/org/repo.git")
    for bad in [
        "http://github.com/x",
        "ssh://git@github.com/x",
        "https://user:pw@h/x",
        "https://127.0.0.1/x",
        "file:///etc",
    ]:
        with pytest.raises(IngestionError):
            validate_remote_url(bad)
    assert validate_branch("release/1.2") == "release/1.2"
    for bad in ["-rf", "a..b", "x y"]:
        with pytest.raises(IngestionError):
            validate_branch(bad)
