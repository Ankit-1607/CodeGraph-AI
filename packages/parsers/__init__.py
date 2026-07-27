"""Language parsers. Each parser emits CCIM `ParsedFile` records; AST types never leak out."""

from packages.parsers.registry import get_parser_for_language, get_parser_for_path

__all__ = ["get_parser_for_language", "get_parser_for_path"]
