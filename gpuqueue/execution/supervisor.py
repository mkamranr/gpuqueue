"""Supervising one attempt from launch to confirmed termination."""

import os
import selectors
import signal
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from gpuqueue.execution.log_capture import LogWriter
from gpuqueue.execution.process_runner import ManagedProcess
from gpuqueue.logging import get_logger

_READ_BYTES: Final = 64 * 1024
_MEMBER_POLL_SECONDS: Final = 0.05
_KILL_RETRY_SECONDS: Final = 1.0
_MAX_WAIT_SECONDS: Final = 3600.0  # The kernel cannot wait for more than about 24 days.
_UNCONFIRMED_WARNING_SECONDS: Final = 10.0

_log = get_logger("execution")


class StopReason(StrEnum):
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    SHUTDOWN = "daemon_shutdown"
    NOT_RECORDED = "start_not_recorded"


class StopRequest:
    """Lets other threads ask a supervisor to stop its process, at any time and repeatedly."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._descriptor: int | None = os.eventfd(0, os.EFD_NONBLOCK | os.EFD_CLOEXEC)
        self.reason: StopReason | None = None
        self.max_grace_seconds: float | None = None

    def __call__(self, reason: StopReason, *, max_grace_seconds: float | None = None) -> None:
        with self._lock:
            self.reason = self.reason or reason
            if max_grace_seconds is not None:
                self.max_grace_seconds = max_grace_seconds
            if self._descriptor is not None:
                os.eventfd_write(self._descriptor, 1)

    @property
    def descriptor(self) -> int:
        if self._descriptor is None:
            raise RuntimeError("the stop request is closed")
        return self._descriptor

    def acknowledge(self) -> None:
        os.eventfd_read(self.descriptor)

    def close(self) -> None:
        with self._lock:
            if self._descriptor is not None:
                os.close(self._descriptor)
                self._descriptor = None


@dataclass(frozen=True, slots=True)
class Ending:
    exit_code: int
    """Negative means killed by that signal."""
    stop_reason: StopReason | None
    """Why GPUQueue stopped the process, or ``None`` if it ended by itself."""


class ProcessSupervisor:
    """Captures output, enforces the timeout, and stops the process on request.

    ``run`` returns only once every process of the workload is confirmed gone. If that never
    happens, for example because one is stuck in a driver call, it keeps trying and never returns.
    That is intended: the GPU is still in use.
    """

    def __init__(
        self,
        process: ManagedProcess,
        *,
        stdout: LogWriter,
        stderr: LogWriter,
        stop_request: StopRequest,
        timeout_seconds: float,
        grace_seconds: float,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._process = process
        self._stop_request = stop_request
        self._grace = grace_seconds
        self._monotonic = monotonic
        self._timeout_at = monotonic() + timeout_seconds
        self._stop_reason: StopReason | None = None
        self._terminating_since: float | None = None
        self._kill_at = 0.0
        self._warn_at = 0.0
        self._leader_exited = False
        self._selector = selectors.DefaultSelector()
        self._selector.register(process.stdout, selectors.EVENT_READ, stdout)
        self._selector.register(process.stderr, selectors.EVENT_READ, stderr)
        self._selector.register(process.pidfd, selectors.EVENT_READ, "leader")
        self._selector.register(stop_request.descriptor, selectors.EVENT_READ, "stop")

    def run(self) -> Ending:
        with self._selector:
            while not self._is_finished():
                for key, _ in self._selector.select(self._wait_seconds()):
                    if isinstance(key.data, LogWriter):
                        self._read(key.fd, key.data)
                    elif key.data == "leader":
                        self._leader_exited = True
                        self._selector.unregister(key.fd)
                    else:
                        self._stop_request.acknowledge()
            self._drain()
        return Ending(self._process.reap(), self._stop_reason)

    def _is_finished(self) -> bool:
        """Advance termination as far as the clock allows and report whether all is over."""
        now = self._monotonic()
        if self._leader_exited:
            members = self._process.live_members()
            if not members:
                return True
            if self._terminating_since is None:
                # The job is over, but children it left behind may still be using the GPU.
                _log.info("process.children_left_behind", pid=self._process.pid, count=len(members))
                self._terminate(now)
        elif self._stop_reason is None:
            if self._stop_request.reason is not None:
                self._stop_reason = self._stop_request.reason
            elif now >= self._timeout_at:
                self._stop_reason = StopReason.TIMEOUT
            if self._stop_reason is not None:
                self._terminate(now)

        if self._terminating_since is None:
            return False
        limit = self._stop_request.max_grace_seconds
        if limit is not None and self._kill_at > now + limit:
            self._kill_at = now + limit
        if now >= self._kill_at:
            self._process.signal(signal.SIGKILL)
            self._kill_at = now + _KILL_RETRY_SECONDS
            if now >= self._warn_at:
                self._warn_at = now + _UNCONFIRMED_WARNING_SECONDS
                if now - self._terminating_since > self._grace + _KILL_RETRY_SECONDS:
                    _log.error(
                        "process.termination_unconfirmed",
                        pid=self._process.pid,
                        remaining=[member.pid for member in self._process.live_members()],
                    )
        return False

    def _terminate(self, now: float) -> None:
        self._terminating_since = now
        self._kill_at = now + self._grace
        self._process.signal(signal.SIGTERM)

    def _wait_seconds(self) -> float:
        now = self._monotonic()
        if self._terminating_since is None:
            if self._leader_exited:
                return 0
            return min(max(self._timeout_at - now, 0), _MAX_WAIT_SECONDS)
        until_kill = max(self._kill_at - now, 0)
        # Nothing announces the end of the leader's children, so look for it.
        return (
            min(until_kill, _MEMBER_POLL_SECONDS)
            if self._leader_exited
            else min(until_kill, _MAX_WAIT_SECONDS)
        )

    def _read(self, descriptor: int, writer: LogWriter) -> bool:
        """Copy one block and return whether there may be more."""
        try:
            data = os.read(descriptor, _READ_BYTES)
        except BlockingIOError:
            return False
        if not data:
            self._selector.unregister(descriptor)
            return False
        writer.write(data)
        return True

    def _drain(self) -> None:
        """Read what the processes wrote before they ended, without waiting for end of file.

        A process that escaped the session could hold the pipe open forever.
        """
        for key in list(self._selector.get_map().values()):
            if isinstance(key.data, LogWriter):
                while self._read(key.fd, key.data):
                    pass
