"""Loopback-only Explorer server with disposable storage and deterministic AI."""

import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import uvicorn

from apps.api.main import create_app
from apps.api.routes import reasoning
from packages.core.config import Settings, get_settings
from packages.llm.interfaces import LLMRequest, TaskType
from packages.llm.providers.fake import FakeLLMProvider, grounded_output
from packages.storage.database import get_engine
from packages.storage.models import Base


def build_test_provider(_: Settings) -> FakeLLMProvider:
    def generate(request: LLMRequest) -> dict[str, Any]:
        if request.task_type is not TaskType.INVESTIGATION:
            return grounded_output(request)
        snippets = [
            item
            for item in request.evidence_packet["evidence"]
            if item["type"] == "SOURCE_SNIPPET" and "    return 7" in item["data"]["content"]
        ]
        evidence = snippets[:1]
        revised = "Use eleven instead" in request.user_prompt
        return {
            "task_type": "INVESTIGATION",
            "summary": "Change the fixture return value.",
            "sections": [],
            "limitations": [],
            "confidence": "MEDIUM",
            "suggested_followups": [],
            "edits": [
                {
                    "evidence_id": item["evidence_id"],
                    "before": "    return 7",
                    "after": "    return 11" if revised else "    return 8",
                }
                for item in evidence
            ],
        }

    return FakeLLMProvider(generator=generate)


def main() -> None:
    for key in tuple(os.environ):
        if key.lower() in Settings.model_fields or key.upper() == "CODEGRAPH_REASONING_CONFIG":
            del os.environ[key]
    original_directory = Path.cwd()
    output = Path(os.environ["CODEGRAPH_E2E_OUTPUT_DIR"])
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="server-", dir=output) as directory:
        os.chdir(directory)
        try:
            os.environ.update(
                APP_ENV="development",
                DATABASE_URL="sqlite+pysqlite:///browser.sqlite",
                JAVA_RESOLVER_MODE="lexical",
                ALLOW_LOCAL_REPOSITORY_PATHS="true",
                ALLOW_LOCAL_PATCH_APPLY="true",
                LLM_ENABLED="true",
                LLM_PROVIDER="fake",
                LLM_SOURCE_POLICY="SOURCE_ALLOWED",
                EMBEDDING_PROVIDER="hashing",
            )
            get_settings.cache_clear()
            engine = get_engine()
            Base.metadata.create_all(engine)
            reasoning.build_provider = build_test_provider
            try:
                uvicorn.run(create_app(), host="127.0.0.1", port=int(sys.argv[1]))
            finally:
                engine.dispose()
        finally:
            os.chdir(original_directory)


if __name__ == "__main__":
    main()
