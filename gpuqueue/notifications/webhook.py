"""The built-in notifier: an HTTP request for each event."""

import hashlib
import hmac
import json
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Final

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from gpuqueue.config import ExpandedPath
from gpuqueue.notifications.base import Notification, UndeliverableError

_WORTH_REPEATING: Final = frozenset({408, 425, 429})


class WebhookOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    url: str | None = None
    url_file: ExpandedPath | None = None
    """Instead of ``url``, if the address itself is a secret."""
    secret_file: ExpandedPath | None = None
    """Contains what requests are signed with."""
    timeout_seconds: float = Field(default=10, gt=0, le=60)


class WebhookNotifier:
    def __init__(
        self,
        options: Mapping[str, Any],
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        try:
            parsed = WebhookOptions.model_validate(dict(options))
        except ValidationError as exc:
            problems = exc.errors(include_url=False, include_context=False, include_input=False)
            raise ValueError(
                "; ".join(f"{error['loc'][0]}: {error['msg']}" for error in problems)
            ) from None
        if (parsed.url is None) == (parsed.url_file is None):
            raise ValueError("give either url or url_file")
        url = parsed.url or _read(parsed.url_file)
        # Never repeat the address in a message: many services put a secret into it.
        try:
            valid = httpx.URL(url).scheme in ("http", "https") and bool(httpx.URL(url).host)
        except httpx.InvalidURL:
            valid = False
        if not valid:
            raise ValueError("the address must start with https:// or http://")
        self._url = url
        self._secret = _read(parsed.secret_file).encode() if parsed.secret_file else None
        self._clock = clock
        self._http = httpx.Client(timeout=parsed.timeout_seconds, transport=transport)

    def notify(self, notification: Notification) -> None:
        body = json.dumps(
            {
                "id": notification.id,
                "event": notification.event,
                "created_at": notification.created_at.isoformat(),
                "summary": notification.summary,
                "job": {
                    "id": notification.job_id,
                    "name": notification.job_name,
                    "status": notification.job_status,
                    "group": notification.group,
                    "submitted_by": notification.submitted_by,
                },
                "attempt": notification.attempt_number,
                "error_message": notification.error_message,
                "details": notification.details,
            }
        ).encode()
        headers = {"Content-Type": "application/json", "User-Agent": "gpuqueue"}
        if self._secret is not None:
            timestamp = str(int(self._clock()))
            signature = hmac.new(self._secret, f"{timestamp}.".encode() + body, hashlib.sha256)
            headers["X-GPUQueue-Timestamp"] = timestamp
            headers["X-GPUQueue-Signature"] = f"sha256={signature.hexdigest()}"
        try:
            # A redirect is not followed, because it could lead anywhere.
            status = self._http.post(self._url, content=body, headers=headers).status_code
        except httpx.RequestError as exc:
            raise ConnectionError(f"the request failed ({type(exc).__name__})") from None
        if 200 <= status < 300:
            return
        message = f"the receiver answered with status {status}"
        if 300 <= status < 500 and status not in _WORTH_REPEATING:
            raise UndeliverableError(message)
        raise ConnectionError(message)

    def close(self) -> None:
        self._http.close()


def _read(path: Path | None) -> str:
    if path is None:
        raise ValueError("a file must be named")
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"cannot read '{path}': {exc}") from None
    if not text:
        raise ValueError(f"'{path}' is empty")
    return text
