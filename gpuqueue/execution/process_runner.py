"""Starting, signalling, and reaping one workload and all of its children."""

import os
import subprocess
from collections.abc import Mapping, Sequence
from signal import SIGKILL, Signals, pidfd_send_signal

from gpuqueue.execution.proc import (
    ProcessInfo,
    live_session_members,
    read_process,
    start_identity,
)
from gpuqueue.logging import get_logger

_log = get_logger("execution")


def signal_process(process: ProcessInfo, signum: Signals) -> None:
    """Signal one process, unless its PID has passed to another since it was listed."""
    try:
        pidfd = os.pidfd_open(process.pid)
    except OSError:
        return
    try:
        # The handle now pins one process; make sure it is still the one that was listed.
        current = read_process(process.pid)
        if current is not None and current.start_ticks == process.start_ticks:
            pidfd_send_signal(pidfd, signum)
    except ProcessLookupError:
        pass
    except PermissionError:
        _log.warning("process.signal_denied", pid=process.pid, signal=signum.name)
    finally:
        os.close(pidfd)


class ManagedProcess:
    """A workload running in its own session.

    The leader is not reaped until ``reap``. Until then the kernel cannot reuse its PID, nor the
    process group and session of the same number, so signals cannot reach a stranger.
    """

    def __init__(self, argv: Sequence[str], *, cwd: str, env: Mapping[str, str]) -> None:
        """Start the process. Raises ``OSError`` or ``ValueError`` if it cannot be started."""
        self._popen = subprocess.Popen(  # noqa: S603 - running the user's command is the purpose
            list(argv),
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            bufsize=0,
        )
        self.pid = self._popen.pid
        assert self._popen.stdout is not None  # noqa: S101 - requested above
        assert self._popen.stderr is not None  # noqa: S101
        self.stdout = self._popen.stdout.fileno()
        self.stderr = self._popen.stderr.fileno()
        self._reaped = False
        try:
            os.set_blocking(self.stdout, False)
            os.set_blocking(self.stderr, False)
            self.pidfd = os.pidfd_open(self.pid)
            """Becomes readable when the leader exits."""
            self.start_identity = start_identity(self.pid)
        except BaseException:
            # The caller will conclude that nothing was started, so make that true.
            self.signal(SIGKILL)
            self._popen.communicate()
            raise

    def live_members(self) -> list[ProcessInfo]:
        """Return the running processes of this workload, the leader included."""
        return live_session_members(self.pid)

    def signal(self, signum: Signals) -> None:
        """Signal every process of the workload."""
        if self._reaped:
            raise RuntimeError("the process has been reaped; its PID may belong to another")
        try:
            os.killpg(self.pid, signum)
        except ProcessLookupError:
            pass
        except PermissionError:
            _log.warning("process.signal_denied", pid=self.pid, signal=signum.name)
        # Children that moved to another process group are not covered by killpg.
        for member in self.live_members():
            if member.pgid != self.pid:
                signal_process(member, signum)

    def abandon(self) -> None:
        """Kill everything and release all handles. Some processes may take longer to end."""
        self.signal(SIGKILL)
        try:
            self._popen.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _log.error("process.termination_unconfirmed", pid=self.pid)
        self._close()

    def reap(self) -> int:
        """Collect the exited leader and close all handles. Negative means killed by a signal."""
        code = self._popen.wait()
        self._close()
        return code

    def _close(self) -> None:
        self._reaped = True
        os.close(self.pidfd)
        for stream in (self._popen.stdout, self._popen.stderr):
            if stream is not None:
                stream.close()
