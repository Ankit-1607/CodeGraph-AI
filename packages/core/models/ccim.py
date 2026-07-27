from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from packages.core.enums import (
    Language,
    ParseStatus,
    ReferenceKind,
    ResolutionStatus,
    SymbolKind,
)


class SourceLocation(BaseModel):
    """1-based lines; 0-based columns (Tree-sitter convention), end exclusive."""

    model_config = ConfigDict(frozen=True)

    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    start_column: int = Field(ge=0)
    end_column: int = Field(ge=0)


class ParsedSymbol(BaseModel):
    """A declaration found in one file. `local_id` is unique within the file."""

    local_id: str
    kind: SymbolKind
    name: str
    qualified_name: str
    signature: str | None = None
    parent_local_id: str | None = None
    visibility: str | None = None
    location: SourceLocation
    modifiers: list[str] = Field(default_factory=list)
    type_text: str | None = None  # declared type of fields / return type of methods
    parameter_types: list[str] | None = None
    extends: list[str] = Field(default_factory=list)  # type names as written in source
    implements: list[str] = Field(default_factory=list)
    metadata: dict[str, object] = Field(default_factory=dict)


class ParsedReference(BaseModel):
    """A syntactic use site (call, import, type reference...). Unresolved until a resolver runs."""

    reference_kind: ReferenceKind
    text: str
    location: SourceLocation
    source_local_id: str | None = None  # enclosing declaration, None for file-level
    resolution_status: ResolutionStatus = ResolutionStatus.NOT_ATTEMPTED
    # Syntactic hints the resolver may use; never treated as resolved facts.
    receiver_text: str | None = None
    member_name: str | None = None
    argument_count: int | None = None
    metadata: dict[str, object] = Field(default_factory=dict)


class ParseDiagnostic(BaseModel):
    message: str
    location: SourceLocation | None = None
    severity: str = "ERROR"


class ParsedFile(BaseModel):
    path: str
    language: Language
    parse_status: ParseStatus
    package: str | None = None
    imports: list[str] = Field(default_factory=list)
    symbols: list[ParsedSymbol] = Field(default_factory=list)
    references: list[ParsedReference] = Field(default_factory=list)
    diagnostics: list[ParseDiagnostic] = Field(default_factory=list)
    line_count: int = 0
    parser_name: str = ""
    parser_version: str = ""

    def symbols_of_kind(self, *kinds: SymbolKind) -> list[ParsedSymbol]:
        return [s for s in self.symbols if s.kind in kinds]

    def symbol_by_local_id(self, local_id: str) -> ParsedSymbol | None:
        return next((s for s in self.symbols if s.local_id == local_id), None)
