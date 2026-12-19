"""
Body Size Limit Middleware

Rejects request bodies larger than ``max_bytes`` with 413 on selected path
prefixes (the prompt-enhancement routes). Both a declared Content-Length and
chunked bodies without one are enforced: chunked bodies are buffered up to
the limit and then replayed to the app, so memory use is bounded by
``max_bytes``.
"""

import json
import logging
from collections.abc import Iterable

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)


class BodySizeLimitMiddleware:
    """Pure ASGI middleware enforcing a maximum request body size."""

    def __init__(
        self, app: ASGIApp, max_bytes: int, path_prefixes: Iterable[str]
    ) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.prefixes = tuple(path_prefixes)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method") not in ("POST", "PUT", "PATCH")
            or not scope.get("path", "").startswith(self.prefixes)
        ):
            await self.app(scope, receive, send)
            return

        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = 0
                if declared > self.max_bytes:
                    await self._reject(scope, send)
                    return
                break

        # Buffer the body (bounded by max_bytes) so chunked uploads are counted.
        buffered: list[Message] = []
        total = 0
        while True:
            message = await receive()
            buffered.append(message)
            if message["type"] != "http.request":
                break
            total += len(message.get("body", b""))
            if total > self.max_bytes:
                await self._reject(scope, send)
                return
            if not message.get("more_body", False):
                break

        async def replay() -> Message:
            if buffered:
                return buffered.pop(0)
            return await receive()

        await self.app(scope, replay, send)

    async def _reject(self, scope: Scope, send: Send) -> None:
        logger.warning(
            "Rejected %s %s: body exceeds %d bytes",
            scope.get("method"),
            scope.get("path"),
            self.max_bytes,
        )
        body = json.dumps(
            {"detail": f"Request body exceeds {self.max_bytes} bytes"}
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
