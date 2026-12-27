"""Helpers for a program that runs as a job.

They need nothing but the standard library, so this file can also be copied into a project. Outside
GPUQueue they do nothing, so the same program runs with and without it.
"""

import json
import os
import threading
import time
import urllib.request
from collections.abc import Iterable, Iterator, Sized
from typing import Final

_MIN_INTERVAL_SECONDS: Final = 1.0

_lock = threading.Lock()
_last_sent = -_MIN_INTERVAL_SECONDS
_warned = False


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
        # The daemon is on this machine, so a proxy would only get to see the token.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            opener.open(request, timeout=5).close()
        except (OSError, ValueError) as exc:
            if not _warned:  # Not a reason to stop working, nor to fill the log.
                _warned = True
                print(f"Could not report progress to GPUQueue: {exc}", flush=True)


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
    """Return the GPU memory that this job declared, or ``None`` if it did not or is not a job."""
    value = os.environ.get("GPUQUEUE_RESERVED_MEMORY_MB")
    return int(value) if value else None
