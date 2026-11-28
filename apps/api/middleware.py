"""HTTP middleware: request ids, optional API-key authentication, LLM endpoint rate limiting."""

from __future__ import annotations

import hmac
import threading
import time
import uuid
from collections import deque

from fastapi import Request
from fastapi.responses import JSONResponse

from packages.core.config import Settings

_LLM_PATH_MARKERS = ("/explanations/", "/questions", "/reviews", "/investigations")


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


class RateLimiter:
    """Fixed-window-per-key sliding log; in-process only (Redis-backed limiter is a later swap)."""

    def __init__(self, limit_per_minute: int) -> None:
        self.limit = limit_per_minute
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        if self.limit <= 0:
            return True
        now = time.monotonic()
        with self._lock:
            q = self._events.setdefault(key, deque())
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True


def install(app, settings_provider) -> None:  # noqa: ANN001
    limiter_holder: dict[str, RateLimiter] = {}

    @app.middleware("http")
    async def _request_pipeline(request: Request, call_next):  # noqa: ANN001, ANN202
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        request.state.request_id = request_id
        settings: Settings = settings_provider()
        path = request.url.path

        if path.startswith("/api/") and settings.api_keys:
            presented = request.headers.get("x-api-key", "")
            if not any(hmac.compare_digest(presented, k.strip()) for k in settings.api_keys.split(",") if k.strip()):
                response = _error(401, "UNAUTHORIZED", "missing or invalid API key")
                response.headers["x-request-id"] = request_id
                return response

        if any(m in path for m in _LLM_PATH_MARKERS) and request.method == "POST":
            limiter = limiter_holder.get("llm")
            if limiter is None or limiter.limit != settings.llm_rate_limit_per_minute:
                limiter = limiter_holder["llm"] = RateLimiter(settings.llm_rate_limit_per_minute)
            client_key = request.headers.get("x-api-key") or (request.client.host if request.client else "anon")
            if not limiter.allow(client_key):
                response = _error(429, "RATE_LIMITED", "too many reasoning requests; retry later")
                response.headers["x-request-id"] = request_id
                return response

        response = await call_next(request)
        response.headers["x-request-id"] = request_id
        return response
