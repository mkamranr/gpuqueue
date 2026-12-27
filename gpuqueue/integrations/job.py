"""Helpers for a program that runs as a job.

They need nothing but the standard library, so this file can also be copied into a project. Outside
GPUQueue they do nothing, so the same program runs with and without it.
"""

import contextlib
import json
import os
import ssl
import threading
import time
import urllib.request
from collections.abc import Iterable, Iterator, Sized
from typing import Any, Final

_MIN_INTERVAL_SECONDS: Final = 1.0

PAUSED_EXIT_CODE: Final = 75
"""Exit with this after saving your work because ``pause_requested()`` said so."""

_lock = threading.Lock()
_last_sent = -_MIN_INTERVAL_SECONDS
_warned = False
_last_asked = -_MIN_INTERVAL_SECONDS
_pause = False


def report_progress(percent: float, message: str | None = None) -> None:
    """Show how far the job is. Cheap enough to call in every step, and it never raises.

    Reports less than a second after the last one are dropped, except for 100 percent.
    """
    global _last_sent, _warned
    url, token = os.environ.get("GPUQUEUE_PROGRESS_URL"), os.environ.get("GPUQUEUE_PROGRESS_TOKEN")
    if not url or not token:
        return
    percent = min(max(float(percent), 0.0), 100.0)
    with _lock:
        now = time.monotonic()
        if percent < 100 and now - _last_sent < _MIN_INTERVAL_SECONDS:
            return
        _last_sent = now
        body: dict[str, object] = {"progress_percent": percent}
        if message is not None:
            body["progress_message"] = message[:500]
        request = urllib.request.Request(  # noqa: S310 - the address comes from the daemon
            url,
            json.dumps(body).encode(),
            {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        try:
            _open(request).close()
        except (OSError, ValueError) as exc:
            if not _warned:  # Not a reason to stop working, nor to fill the log.
                _warned = True
                print(f"Could not report progress to GPUQueue: {exc}", flush=True)


def pause_requested() -> bool:
    """Whether someone asked this job to pause. Cheap enough to call in every step.

    If so, save your work and exit with ``PAUSED_EXIT_CODE``. The job gives up its GPU, and
    once it is resumed, the same command runs again, so it must then continue from what it saved.
    Submit the job as pausable, or it is never asked.
    """
    global _last_asked, _pause
    url, token = os.environ.get("GPUQUEUE_PROGRESS_URL"), os.environ.get("GPUQUEUE_PROGRESS_TOKEN")
    if not url or not token:
        return False
    with _lock:
        now = time.monotonic()
        if now - _last_asked >= _MIN_INTERVAL_SECONDS:
            _last_asked = now
            request = urllib.request.Request(  # noqa: S310 - the address comes from the daemon
                url, headers={"Authorization": f"Bearer {token}"}
            )
            # If the daemon does not answer, carry on as before.
            with contextlib.suppress(OSError, ValueError), _open(request) as response:
                _pause = bool(json.load(response).get("pause_requested"))
        return _pause


def _open(request: urllib.request.Request) -> Any:
    if request.type != "https":
        # The daemon is on this machine or in a private network. A proxy could read the token.
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return direct.open(request, timeout=5)
    # On a worker whose daemon uses a private certificate, this names the file with it.
    context = ssl.create_default_context(cafile=os.environ.get("GPUQUEUE_CA_FILE"))
    return urllib.request.urlopen(request, timeout=5, context=context)  # noqa: S310


def track[T](items: Iterable[T], total: int | None = None, name: str = "Step") -> Iterator[T]:
    """Yield the items and report progress after each: ``for batch in track(loader): ...``.

    ``total`` is only needed for items without a length.
    """
    if total is None and isinstance(items, Sized):
        total = len(items)
    for number, item in enumerate(items, start=1):
        yield item
        if total:
            report_progress(100 * number / total, f"{name} {number} of {total}")


def reserved_memory_mb() -> int | None:
    """Return what this job declared per GPU, or ``None`` if it did not or is not a job."""
    value = os.environ.get("GPUQUEUE_RESERVED_MEMORY_MB")
    return int(value) if value else None
