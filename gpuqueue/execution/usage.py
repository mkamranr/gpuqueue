"""Measuring how much GPU memory each attempt really uses."""

from collections import defaultdict

from gpuqueue.database import Database
from gpuqueue.exceptions import DatabaseError
from gpuqueue.execution.environment import ATTEMPT_VARIABLE
from gpuqueue.execution.proc import read_variable
from gpuqueue.logging import get_logger
from gpuqueue.telemetry import HardwareSnapshot

_log = get_logger("usage")


class UsageRecorder:
    """Keeps the highest memory use of each attempt on each GPU.

    The driver reports memory by process, and a process belongs to the attempt that is named in its
    environment. Where the driver does not report it, or shows process IDs that mean nothing here
    (as in most containers), nothing is recorded. Short peaks between two samples are missed.
    """

    def __init__(self, database: Database) -> None:
        self._database = database
        self._recorded: dict[tuple[str, str], int] = {}

    def record(self, snapshot: HardwareSnapshot) -> None:
        """Take in a sample. Called on the telemetry thread, which it must not disturb."""
        used: defaultdict[tuple[str, str], int] = defaultdict(int)
        for item in snapshot.devices:
            processes = item.metrics.process_memory_mb if item.metrics else None
            for pid, memory_mb in (processes or {}).items():
                attempt_id = read_variable(pid, ATTEMPT_VARIABLE)
                if attempt_id is not None:
                    used[attempt_id, item.device.uuid] += memory_mb
        higher = {
            key: memory_mb
            for key, memory_mb in used.items()
            if memory_mb > self._recorded.get(key, 0)
        }
        # The database keeps the maximum, so forgetting a peak costs no more than a write.
        self._recorded = {key: value for key, value in self._recorded.items() if key in used}
        if not higher:
            return
        try:
            with self._database.write() as uow:
                for (attempt_id, gpu_uuid), memory_mb in higher.items():
                    uow.reservations.record_usage(attempt_id, gpu_uuid, used_memory_mb=memory_mb)
        except DatabaseError as exc:
            _log.error("usage.record_failed", error_code=exc.code, error=exc.message)
            return
        self._recorded |= higher
