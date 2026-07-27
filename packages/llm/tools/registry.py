"""Typed, read-only tool registry. The LLM/orchestrator can only reach repository data here."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from packages.core.exceptions import CodeGraphError
from packages.storage.models.core import RevisionRow


class ToolError(CodeGraphError):
    code = "TOOL_ERROR"


class UnknownToolError(ToolError):
    code = "UNKNOWN_TOOL"


class ToolInputError(ToolError):
    code = "TOOL_INPUT_INVALID"


class ToolLimitError(ToolError):
    code = "TOOL_LIMIT_EXCEEDED"


@dataclass
class ToolContext:
    """Scope every tool call is bound to. Tools cannot escape repository/revision."""

    session: Session
    repository_id: uuid.UUID
    revision: RevisionRow
    max_calls: int = 32
    calls_made: int = 0
    call_log: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    request_model: type[BaseModel]
    response_model: type[BaseModel]
    handler: Callable[[ToolContext, BaseModel], BaseModel]
    read_only: bool = True


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if not spec.read_only:
            raise ToolError("only read-only tools may be registered")
        if spec.name in self._tools:
            raise ToolError(f"tool {spec.name} already registered")
        self._tools[spec.name] = spec

    def names(self) -> list[str]:
        return sorted(self._tools)

    def spec(self, name: str) -> ToolSpec:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise UnknownToolError(f"unknown tool {name!r}") from exc

    def describe(self) -> list[dict[str, Any]]:
        return [
            {
                "name": s.name,
                "description": s.description,
                "input_schema": s.request_model.model_json_schema(),
            }
            for s in self._tools.values()
        ]

    def invoke(self, ctx: ToolContext, name: str, payload: dict[str, Any] | BaseModel) -> BaseModel:
        spec = self.spec(name)
        if ctx.calls_made >= ctx.max_calls:
            raise ToolLimitError(f"tool call budget ({ctx.max_calls}) exhausted")
        try:
            request = payload if isinstance(payload, spec.request_model) else spec.request_model.model_validate(payload)
        except ValidationError as exc:
            raise ToolInputError(f"invalid input for {name}: {exc.errors()[0].get('msg', 'validation error')}") from exc
        started = time.perf_counter()
        ctx.calls_made += 1
        result = spec.handler(ctx, request)
        ctx.call_log.append({"tool": name, "duration_ms": int((time.perf_counter() - started) * 1000)})
        return result
