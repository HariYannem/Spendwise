"""Keep each worker's in-flight requests within its database pool, and fail overload cleanly.

Stress testing showed that with up to 40 request threads per worker but only 10 pooled
connections, requests timed out waiting for a connection after DB_POOL_TIMEOUT_SECONDS and
surfaced as HTTP 500s on every endpoint. Admitting at most `settings.request_concurrency`
requests at a time makes the rest wait in the event loop (cheap) instead, and any overload that
still happens returns 503 with Retry-After, which clients can retry.
"""

from __future__ import annotations

import asyncio
import json

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

RETRY_AFTER_SECONDS = "2"
_BUSY_BODY = json.dumps({"detail": "The server is busy. Please try again in a moment."}).encode()


class ConcurrencyLimitMiddleware:
    """Pure ASGI middleware: a per-process semaphore around each HTTP request."""

    def __init__(self, app: ASGIApp, limit: int, queue_timeout: float) -> None:
        self.app = app
        self.limit = limit
        self.queue_timeout = queue_timeout
        self._sem: asyncio.Semaphore | None = None  # created lazily inside the running loop

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") == "OPTIONS":
            await self.app(scope, receive, send)
            return
        if self._sem is None:
            self._sem = asyncio.Semaphore(self.limit)
        try:
            await asyncio.wait_for(self._sem.acquire(), timeout=self.queue_timeout)
        except TimeoutError:
            await _send_busy(send)
            return
        try:
            await self.app(scope, receive, send)
        finally:
            self._sem.release()


async def _send_busy(send: Send) -> None:
    await send({
        "type": "http.response.start",
        "status": 503,
        "headers": [
            (b"content-type", b"application/json"),
            (b"retry-after", RETRY_AFTER_SECONDS.encode()),
            (b"content-length", str(len(_BUSY_BODY)).encode()),
        ],
    })
    await send({"type": "http.response.body", "body": _BUSY_BODY})


async def pool_timeout_handler(request: Request, exc: Exception) -> JSONResponse:
    """SQLAlchemy pool exhausted: report overload (503), not a server bug (500)."""
    return JSONResponse(
        status_code=503,
        content={"detail": "The server is busy. Please try again in a moment."},
        headers={"Retry-After": RETRY_AFTER_SECONDS},
    )
