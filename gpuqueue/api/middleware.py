"""What happens around every request: an ID, a size limit, and measurements."""

import re
import time
import uuid
from typing import Final

import structlog
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from gpuqueue.constants import API_PREFIX, MAX_REQUEST_ID_LENGTH
from gpuqueue.metrics import RuntimeMetrics

REQUEST_ID_HEADER: Final = "X-Request-ID"

MAX_REQUEST_BYTES: Final = 4 * 1024 * 1024
"""More than any valid request. The body is read before the key is checked."""

_VALID_ID: Final = re.compile(rf"[A-Za-z0-9._-]{{1,{MAX_REQUEST_ID_LENGTH}}}")
_METHODS: Final = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
_OTHER: Final = "other"


class RequestMiddleware:
    """Everything logged while a request is handled carries its ID, which the answer repeats."""

    def __init__(self, app: ASGIApp, *, metrics: RuntimeMetrics) -> None:
        self._app = app
        self._metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        given = headers.get(b"x-request-id", b"").decode("latin-1")
        request_id = given if _VALID_ID.fullmatch(given) else uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        status, received = 500, 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > MAX_REQUEST_BYTES:
                raise HTTPException(413, "The request is too large.")
            return message

        async def tagged_send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message["headers"] = [
                    *message.get("headers", []),
                    (REQUEST_ID_HEADER.lower().encode(), request_id.encode()),
                ]
            await send(message)

        started = time.monotonic()
        with structlog.contextvars.bound_contextvars(request_id=request_id):
            try:
                await self._app(scope, limited_receive, tagged_send)
            finally:
                # The route's pattern, not the path: paths contain IDs, and strangers choose them.
                route = _pattern(scope)
                method = scope["method"] if scope["method"] in _METHODS else _OTHER
                self._metrics.request_handled(
                    method, route, status, seconds=time.monotonic() - started
                )


def _pattern(scope: Scope) -> str:
    path = getattr(scope.get("route"), "path", None)
    if path is None:
        return _OTHER
    # Some versions of FastAPI leave out what the route was mounted under.
    under_prefix = scope["path"].startswith(f"{API_PREFIX}/") and not path.startswith(API_PREFIX)
    return f"{API_PREFIX}{path}" if under_prefix else str(path)
