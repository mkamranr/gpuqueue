"""Starting a server inside a job, using it, and stopping it again."""

import contextlib
import os
import random
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Final

from gpuqueue.integrations.gpu import read_memory_share

_POLL_SECONDS: Final = 0.25
_STOP_SECONDS: Final = 10
_PORTS: Final = range(20000, 32768)
"""Below those that Linux hands out by default."""

# Servers started here are on this machine, so never ask a proxy.
_local = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class IntegrationError(Exception):
    """Something the user has to know. The message says it all."""


def free_port() -> int:
    """Choose a port for a server that will bind it itself, some seconds from now.

    Not one that the system offers: it could give the same one to any other program until then.
    Random, so that jobs that start together do not choose the same.
    """
    for port in random.sample(_PORTS, 100):
        with contextlib.suppress(OSError), closing(socket.create_server(("127.0.0.1", port))):
            return port
    raise IntegrationError("No free port was found.")


@contextmanager
def running_server(
    command: Sequence[str], *, ready_url: str, timeout: float, cwd: Path | None = None
) -> Iterator[subprocess.Popen[bytes]]:
    """Run a server while the block does, which starts once ``ready_url`` answers."""
    process = _start(command, cwd=cwd)
    try:
        deadline = time.monotonic() + timeout
        while not _answers(ready_url):
            check_alive(process)
            if time.monotonic() > deadline:
                raise IntegrationError(f"{ready_url} did not answer within {timeout:g} seconds.")
            time.sleep(_POLL_SECONDS)
        # Something else could be answering if the server failed to get its port.
        check_alive(process)
        yield process
    finally:
        _stop(process)


def check_alive(server: subprocess.Popen[bytes]) -> None:
    if server.poll() is not None:
        raise IntegrationError(f"The server ended with exit code {server.returncode}.")


def run_with_server(
    server: Sequence[str], client: Sequence[str], *, ready_path: str, timeout: float
) -> int:
    """Run ``client`` while ``server`` does, and return the client's exit code."""
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    gpu_count = os.environ.get("GPUQUEUE_GPU_COUNT", "1")
    values = {"{port}": str(port), "{url}": url, "{gpu_count}": gpu_count}
    if any("{gpu_fraction}" in argument for argument in server):
        share = read_memory_share()
        if share is None:
            raise IntegrationError(
                "{gpu_fraction} is only known in a job that declared its memory and has a GPU."
            )
        # Rounded down, because it is a limit.
        values["{gpu_fraction}"] = f"{int(share.fraction * 1000) / 1000:.3f}"
    server, client = _fill_in(server, values), _fill_in(client, values)
    with running_server(server, ready_url=url + ready_path, timeout=timeout) as process:
        print(f"The server is ready at {url}", file=sys.stderr, flush=True)
        worker = _start(client, env=os.environ | {"GPUQUEUE_SERVER_URL": url})
        try:
            while (code := worker.poll()) is None:
                check_alive(process)
                time.sleep(_POLL_SECONDS)
        finally:
            _stop(worker)
    return code if code >= 0 else 128 - code


def _fill_in(command: Sequence[str], values: dict[str, str]) -> list[str]:
    filled = []
    for argument in command:
        for name, value in values.items():
            argument = argument.replace(name, value)
        filled.append(argument)
    return filled


def _start(
    command: Sequence[str], *, cwd: Path | None = None, env: dict[str, str] | None = None
) -> subprocess.Popen[bytes]:
    # In the job's session, so that the daemon stops it with the job, whatever happens here.
    try:
        return subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL)  # noqa: S603
    except OSError as exc:
        raise IntegrationError(f"Cannot run '{command[0]}': {exc.strerror}.") from None


def _stop(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.send_signal(signal.SIGTERM)
    try:
        process.wait(_STOP_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _answers(url: str) -> bool:
    try:
        _local.open(url, timeout=5).close()
    except (OSError, ValueError, urllib.error.HTTPError):
        return False
    return True
