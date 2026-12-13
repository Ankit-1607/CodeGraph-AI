from __future__ import annotations

import re
from pathlib import PurePosixPath

from packages.core.enums import Language

DEFAULT_IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".idea",
        ".vscode",
        ".settings",
        "node_modules",
        "bower_components",
        "__pycache__",
        ".venv",
        "venv",
        "env",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "target",
        "build",
        "out",
        "dist",
        "bin",
        "obj",
        ".gradle",
        ".mvn",
        "generated",
        "generated-sources",
        "generated-test-sources",
    }
)

_EXTENSION_LANGUAGES: dict[str, Language] = {
    ".java": Language.JAVA,
    ".py": Language.PYTHON,
    ".c": Language.C,
    ".h": Language.C,
    ".cc": Language.CPP,
    ".cpp": Language.CPP,
    ".cxx": Language.CPP,
    ".hh": Language.CPP,
    ".hpp": Language.CPP,
    ".hxx": Language.CPP,
    ".js": Language.JAVASCRIPT,
    ".jsx": Language.JAVASCRIPT,
    ".mjs": Language.JAVASCRIPT,
    ".cjs": Language.JAVASCRIPT,
    ".ts": Language.TYPESCRIPT,
    ".tsx": Language.TYPESCRIPT,
    ".mts": Language.TYPESCRIPT,
    ".cts": Language.TYPESCRIPT,
}

SUPPORTED_LANGUAGES: frozenset[Language] = frozenset(_EXTENSION_LANGUAGES.values())


def detect_language(path: str) -> Language:
    suffix = PurePosixPath(path).suffix
    return Language.CPP if suffix == ".C" else _EXTENSION_LANGUAGES.get(suffix.lower(), Language.UNKNOWN)


def is_supported_source(path: str) -> bool:
    return detect_language(path) in SUPPORTED_LANGUAGES


def is_patch_source(path: str) -> bool:
    return (
        is_supported_source(path)
        and re.fullmatch(r"[\w./-]+", path, re.ASCII) is not None
        and all(part and not part.endswith(".") for part in path.split("/"))
    )


def is_ignored_dir(name: str, extra_ignored: frozenset[str] = frozenset()) -> bool:
    return name in DEFAULT_IGNORED_DIRS or name in extra_ignored


def normalize_repo_path(relative_path: str) -> str:
    """Repository-relative path using `/` separators, without leading `./`."""
    normalized = relative_path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.lstrip("/")


def looks_binary(sample: bytes) -> bool:
    return b"\x00" in sample
