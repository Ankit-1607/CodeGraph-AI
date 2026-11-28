"""Versioned prompt templates. A prompt change is a behaviour change: bump the version."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from packages.llm.interfaces import TaskType

PROMPT_DIR = Path(__file__).parent

PROMPT_VERSIONS: dict[TaskType, str] = {
    TaskType.DEPENDENCY_EXPLANATION: "dependency_explanation_v1",
    TaskType.SYMBOL_EXPLANATION: "symbol_explanation_v1",
    TaskType.ARCHITECTURE_EXPLANATION: "architecture_explanation_v1",
    TaskType.IMPACT_EXPLANATION: "impact_explanation_v1",
    TaskType.CODE_DISCOVERY: "code_discovery_v1",
    TaskType.INVESTIGATION: "investigation_v1",
    TaskType.CODE_REVIEW: "code_review_v1",
    TaskType.GIT_EXPLANATION: "git_explanation_v1",
}

_FILES: dict[TaskType, str] = {
    TaskType.DEPENDENCY_EXPLANATION: "dependency_explanation.md",
    TaskType.SYMBOL_EXPLANATION: "symbol_explanation.md",
    TaskType.ARCHITECTURE_EXPLANATION: "architecture_explanation.md",
    TaskType.IMPACT_EXPLANATION: "impact_explanation.md",
    TaskType.CODE_DISCOVERY: "code_discovery.md",
    TaskType.INVESTIGATION: "investigation.md",
    TaskType.CODE_REVIEW: "code_review.md",
    TaskType.GIT_EXPLANATION: "git_explanation.md",
}

SHARED_SYSTEM_VERSION = "shared_system_v1"


@lru_cache
def shared_system_prompt() -> str:
    return (PROMPT_DIR / "shared_system.md").read_text(encoding="utf-8")


@lru_cache
def task_prompt(task_type: TaskType) -> str:
    version = PROMPT_VERSIONS[task_type]
    text = (PROMPT_DIR / _FILES[task_type]).read_text(encoding="utf-8")
    return text.replace("{{prompt_version}}", version)


def prompt_version(task_type: TaskType) -> str:
    return f"{PROMPT_VERSIONS[task_type]}+{SHARED_SYSTEM_VERSION}"
