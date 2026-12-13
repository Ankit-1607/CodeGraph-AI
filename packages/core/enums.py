"""Normalized enumerations shared across the Canonical Code Intelligence Model (CCIM)."""

from enum import StrEnum


class Language(StrEnum):
    JAVA = "JAVA"
    PYTHON = "PYTHON"
    C = "C"
    CPP = "CPP"
    JAVASCRIPT = "JAVASCRIPT"
    TYPESCRIPT = "TYPESCRIPT"
    UNKNOWN = "UNKNOWN"


class SymbolKind(StrEnum):
    REPOSITORY = "REPOSITORY"
    MODULE = "MODULE"
    FILE = "FILE"
    PACKAGE = "PACKAGE"
    CLASS = "CLASS"
    INTERFACE = "INTERFACE"
    ENUM = "ENUM"
    CONSTRUCTOR = "CONSTRUCTOR"
    METHOD = "METHOD"
    FUNCTION = "FUNCTION"
    FIELD = "FIELD"
    PROPERTY = "PROPERTY"
    VARIABLE = "VARIABLE"


class EdgeType(StrEnum):
    """Direction convention: source -> target (A CALLS B: A is caller, B is callee)."""

    CONTAINS = "CONTAINS"
    IMPORTS = "IMPORTS"
    CALLS = "CALLS"
    EXTENDS = "EXTENDS"
    IMPLEMENTS = "IMPLEMENTS"
    USES = "USES"
    REFERENCES = "REFERENCES"
    OVERRIDES = "OVERRIDES"


class ReferenceKind(StrEnum):
    CALL = "CALL"
    IMPORT = "IMPORT"
    TYPE_REFERENCE = "TYPE_REFERENCE"
    FIELD_ACCESS = "FIELD_ACCESS"
    EXTENDS = "EXTENDS"
    IMPLEMENTS = "IMPLEMENTS"


class ResolutionStatus(StrEnum):
    RESOLVED = "RESOLVED"
    AMBIGUOUS = "AMBIGUOUS"
    UNRESOLVED = "UNRESOLVED"
    EXTERNAL = "EXTERNAL"
    NOT_ATTEMPTED = "NOT_ATTEMPTED"


class ParseStatus(StrEnum):
    SUCCESS = "SUCCESS"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class RevisionState(StrEnum):
    BUILDING = "BUILDING"
    ACTIVE = "ACTIVE"
    FAILED = "FAILED"
    SUPERSEDED = "SUPERSEDED"


class AnalysisRunStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class AnalysisStage(StrEnum):
    CLONING = "CLONING"
    DISCOVERY = "DISCOVERY"
    PARSING = "PARSING"
    RESOLVING = "RESOLVING"
    GRAPH = "GRAPH"
    STATIC_ANALYSIS = "STATIC_ANALYSIS"
    INDEXING = "INDEXING"  # chunking + embeddings
    GIT_HISTORY = "GIT_HISTORY"
    PUBLISHING = "PUBLISHING"
