"""
Origin Guard Middleware

Rejects requests whose Origin header is not on the allow-list.

CORS only stops a browser from *reading* a cross-origin response; "simple"
requests (e.g. a form POST) are still sent and executed. Rejecting foreign
Origins closes that gap, so a web page open in the user's browser cannot
drive state-changing routes on the local router.

Requests without an Origin header (curl, SDKs, MCP stdio bridges, other
non-browser clients) are allowed through unchanged.
"""

import json
import logging
from collections.abc import Iterable

from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)


class OriginGuardMiddleware:
    """Pure ASGI middleware (streaming-safe) enforcing an Origin allow-list."""

    def __init__(self, app: ASGIApp, allowed_origins: Iterable[str]) -> None:
        self.app = app
        self.allowed = frozenset(allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        origin = None
        for name, value in scope.get("headers", []):
            if name == b"origin":
                origin = value.decode("latin-1")
                break

        if origin is None or origin in self.allowed:
            await self.app(scope, receive, send)
            return

        logger.warning(
            "Rejected request from disallowed origin %r: %s %s",
            origin,
            scope.get("method"),
            scope.get("path"),
        )
        body = json.dumps({"detail": "Origin not allowed"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
