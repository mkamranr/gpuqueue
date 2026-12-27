"""Reading GPUs and controlling whether they receive jobs."""

from collections.abc import Sequence
from dataclasses import dataclass

from gpuqueue.database import Database, UnitOfWork
from gpuqueue.domain import GPUDevice, Reservation
from gpuqueue.logging import get_logger

_log = get_logger("gpus")


@dataclass(frozen=True, slots=True)
class GPUDetail:
    device: GPUDevice
    reservations: Sequence[Reservation]
    """Those that still block capacity."""


class GPUManager:
    def __init__(self, database: Database) -> None:
        self._database = database

    def list(self) -> Sequence[GPUDetail]:
        """Return every GPU ever detected, by index, those of the daemon's own machine first.

        Those of removed workers are left out.
        """
        with self._database.read() as uow:
            held = uow.reservations.list_held()
            machines = {None, *(worker.name for worker in uow.workers.list())}
            return [
                GPUDetail(device, [item for item in held if item.gpu_uuid == device.uuid])
                for device in sorted(uow.gpus.list(), key=lambda device: device.worker or "")
                if device.worker in machines
            ]

    def get(self, gpu_uuid: str) -> GPUDetail:
        with self._database.read() as uow:
            return _detail(uow, uow.gpus.get(gpu_uuid))

    def set_enabled(self, gpu_uuid: str, *, enabled: bool) -> GPUDetail:
        """Allow or prevent new jobs on a GPU. Jobs already assigned to it are not affected."""
        with self._database.write() as uow:
            changed = uow.gpus.get(gpu_uuid).enabled != enabled
            detail = _detail(uow, uow.gpus.set_enabled(gpu_uuid, enabled=enabled))
        if changed:
            _log.info("gpu.enabled" if enabled else "gpu.disabled", gpu_uuid=gpu_uuid)
        return detail


def _detail(uow: UnitOfWork, device: GPUDevice) -> GPUDetail:
    return GPUDetail(device, uow.reservations.list_held(gpu_uuid=device.uuid))
