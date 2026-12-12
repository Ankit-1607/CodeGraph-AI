from __future__ import annotations

from functools import lru_cache

from packages.core.enums import Language
from packages.core.protocols import LanguageParser
from packages.ingestion.filters import detect_language


@lru_cache
def get_parser_for_language(language: Language) -> LanguageParser | None:
    if language is Language.JAVA:
        from packages.parsers.java.parser import JavaParser

        return JavaParser()
    if language is Language.PYTHON:
        from packages.parsers.python import PythonParser

        return PythonParser()
    if language in {Language.JAVASCRIPT, Language.TYPESCRIPT}:
        from packages.parsers.ecmascript import ECMAScriptParser

        return ECMAScriptParser(language)
    return None


def get_parser_for_path(path: str) -> LanguageParser | None:
    return get_parser_for_language(detect_language(path))
