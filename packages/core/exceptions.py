"""Domain exception hierarchy. API/worker layers map these to transport-specific errors."""


class CodeGraphError(Exception):
    """Base class for all CodeGraph AI domain errors."""

    code: str = "CODEGRAPH_ERROR"


class ConfigurationError(CodeGraphError):
    code = "CONFIGURATION_ERROR"


class NotFoundError(CodeGraphError):
    code = "NOT_FOUND"


class RepositoryNotFoundError(NotFoundError):
    code = "REPOSITORY_NOT_FOUND"


class RevisionNotFoundError(NotFoundError):
    code = "REVISION_NOT_FOUND"


class SymbolNotFoundError(NotFoundError):
    code = "SYMBOL_NOT_FOUND"


class IngestionError(CodeGraphError):
    code = "INGESTION_ERROR"


class UnsafePathError(IngestionError):
    """Path escapes the repository root or is otherwise disallowed."""

    code = "UNSAFE_PATH"


class ParserError(CodeGraphError):
    code = "PARSER_ERROR"
