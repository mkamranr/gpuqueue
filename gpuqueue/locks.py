"""Keeping two processes away from the same data."""

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from gpuqueue.exceptions import DaemonAlreadyRunningError


@contextmanager
def exclusive_lock(database_path: Path, *, owner: str = "GPUQueue daemon") -> Iterator[None]:
    """Ensure that only one process uses a database. The kernel drops the lock if we crash."""
    database_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Resolved, so that two paths to one database lead to the same lock.
    database_path = database_path.resolve()
    path = database_path.with_name(database_path.name + ".lock")
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DaemonAlreadyRunningError(
                f"Another {owner} is already using '{database_path}'."
            ) from None
        yield
    finally:
        os.close(descriptor)
