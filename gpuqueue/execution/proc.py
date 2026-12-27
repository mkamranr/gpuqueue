"""Reading process state from Linux ``/proc``."""

import os
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path

_PROC = Path("/proc")


@dataclass(frozen=True, slots=True)
class ProcessInfo:
    pid: int
    pgid: int
    session: int
    start_ticks: int
    alive: bool
    """False for a zombie, which holds no memory or devices."""


@cache
def boot_id() -> str:
    return (_PROC / "sys/kernel/random/boot_id").read_text().strip()


def read_process(pid: int) -> ProcessInfo | None:
    try:
        raw = (_PROC / str(pid) / "stat").read_text(errors="replace")
    except (FileNotFoundError, ProcessLookupError):
        return None
    # The command name may itself contain spaces and parentheses, so split after the last one.
    fields = raw[raw.rindex(")") + 2 :].split()
    state, threads = fields[0], int(fields[17])
    return ProcessInfo(
        pid=pid,
        pgid=int(fields[2]),
        session=int(fields[3]),
        start_ticks=int(fields[19]),
        # A process whose main thread has exited looks like a zombie while other threads run on.
        alive=state not in "ZX" or threads > 1,
    )


def iter_processes() -> Iterator[ProcessInfo]:
    for name in os.listdir(_PROC):
        if name.isdigit() and (info := read_process(int(name))) is not None:
            yield info


def live_session_members(session: int) -> list[ProcessInfo]:
    """Return the running processes of a session, which outlives changes of process group."""
    return [info for info in iter_processes() if info.session == session and info.alive]


def start_identity(pid: int) -> str | None:
    """Return a value that no other process, before or after, shares with this one."""
    info = read_process(pid)
    return None if info is None else f"{boot_id()}:{info.start_ticks}"


def read_variable(pid: int, name: str) -> str | None:
    """Return a variable from the environment that a process was started with, if it is ours."""
    try:
        environment = (_PROC / str(pid) / "environ").read_bytes()
    except OSError:
        return None
    prefix = f"{name}=".encode()
    entry = next((item for item in environment.split(b"\0") if item.startswith(prefix)), None)
    return None if entry is None else entry[len(prefix) :].decode(errors="replace")


def live_processes_with_variable(name: str, value: str) -> list[ProcessInfo]:
    """Return running processes that were started with ``name=value`` in their environment."""
    entry = f"{name}={value}".encode()
    found = []
    for info in iter_processes():
        try:
            environment = (_PROC / str(info.pid) / "environ").read_bytes()
        except OSError:
            continue  # Gone, or owned by another user and therefore not started by us.
        if info.alive and entry in environment.split(b"\0"):
            found.append(info)
    return found
