"""A background thread that repeats one task."""

import threading
from collections.abc import Callable

from gpuqueue.logging import get_logger


class PeriodicThread:
    """Runs ``cycle`` repeatedly, pausing between runs, until stopped.

    An exception in one cycle is logged and the next cycle still runs, so the thread cannot die
    silently.
    """

    def __init__(
        self,
        name: str,
        cycle: Callable[[], object],
        *,
        interval_seconds: float,
        on_exit: Callable[[], None] | None = None,
    ) -> None:
        self._name = name
        self._cycle = cycle
        self._interval = interval_seconds
        self._on_exit = on_exit
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._log = get_logger(name)

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError(f"the {self._name} thread is already running")
        self._stop.clear()
        # Daemonic: a hung cycle must not prevent the process from exiting.
        self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
        self._thread.start()

    def stop(self, *, timeout_seconds: float) -> None:
        """Wait for the current cycle and stop. Safe to call repeatedly."""
        if self._thread is None:
            return
        self._stop.set()
        self._thread.join(timeout_seconds)
        if self._thread.is_alive():
            self._log.warning(f"{self._name}.stop_timed_out", timeout_seconds=timeout_seconds)
            return
        self._thread = None

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    self._cycle()
                except Exception:
                    self._log.exception(f"{self._name}.cycle_failed")
                self._stop.wait(self._interval)
        finally:
            if self._on_exit is not None:
                self._on_exit()
