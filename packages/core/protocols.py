"""Interfaces (Protocols) implemented by infrastructure packages."""

from __future__ import annotations

from typing import Protocol

from packages.core.enums import Language
from packages.core.models.ccim import ParsedFile


class LanguageParser(Protocol):
    name: str
    version: str
    language: Language

    def parse(self, source: str, path: str) -> ParsedFile:
        """Parse one source file into language-neutral CCIM data. Must not raise on syntax errors."""
        ...
