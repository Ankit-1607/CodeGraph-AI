"""Bounded scan diagnostics safe to expose through the CLI and API."""

import re

from psycopg import Error as PsycopgError
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from packages.core.enums import AnalysisStage
from packages.core.exceptions import IngestionError


def scan_error(stage: AnalysisStage, exc: Exception) -> tuple[str, str]:
    code = type(exc).__name__
    if isinstance(exc, (DBAPIError, PsycopgError)):
        driver = exc.orig if isinstance(exc, DBAPIError) else exc
        code = type(driver).__name__
        state = getattr(driver, "sqlstate", None)
        sqlstate = f", SQLSTATE {state}" if isinstance(state, str) and re.fullmatch(r"[A-Z0-9]{5}", state) else ""
        if "number of parameters must be between 0 and 65535" in str(driver):
            detail = "database request exceeded PostgreSQL's 65,535-parameter limit; report this query shape"
        else:
            detail = "database operation failed; check database availability and schema migrations"
        message = f"{stage}: {detail} ({code}{sqlstate})"
    elif isinstance(exc, SQLAlchemyError):
        message = f"{stage}: database operation failed ({code}); check schema migrations and application version"
    elif isinstance(exc, IngestionError):
        lines = str(exc).splitlines()
        message = f"{stage}: {lines[0][:300] if lines else code}"
    else:
        message = f"{stage}: scan failed ({code}); check configuration and retry, or report the analysis run ID"
    return code, message
