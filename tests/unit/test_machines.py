"""Choosing between machines."""

from typing import Any

from gpuqueue.config import GPUConfig
from gpuqueue.core.resource_manager import BlockReason, Decision, ResourceManager
from gpuqueue.domain import ResourceRequest
from gpuqueue.telemetry import (
    DeviceSnapshot,
    Freshness,
    HardwareSnapshot,
    TelemetryState,
    WorkerTelemetry,
)
from tests.unit.test_resource_manager import SAMPLED, gpu


def state(*gpus: DeviceSnapshot, freshness: Freshness = Freshness.FRESH) -> TelemetryState:
    return TelemetryState(freshness, HardwareSnapshot(SAMPLED, gpus))


def worker(name: str, *gpus: DeviceSnapshot, **options: Any) -> WorkerTelemetry:
    enabled = options.pop("enabled", True)
    return WorkerTelemetry(name, enabled, state(*gpus, **options))


def decide(
    local: tuple[DeviceSnapshot, ...], *workers: WorkerTelemetry, gb: float = 1, **request: Any
) -> Decision:
    telemetry = TelemetryState(Freshness.FRESH, HardwareSnapshot(SAMPLED, local), workers)
    every = [*local]
    for item in workers:
        assert item.state.snapshot is not None
        every += item.state.snapshot.devices
    return ResourceManager(GPUConfig()).decide(
        ResourceRequest(vram_gb=gb, **request),
        telemetry=telemetry,
        enabled={item.device.uuid: True for item in every},
        held=(),
    )


A, B, C, D = gpu("GPU-a", 0), gpu("GPU-b", 0), gpu("GPU-c", 1), gpu("GPU-d", 0)
SMALL = gpu("GPU-s", 0, free=8192, total=8192)


def test_a_job_goes_where_it_was_sent() -> None:
    assert decide((A,), worker("box", B), worker="box").gpu_uuids == ("GPU-b",)
    assert decide((A,), worker("box", SMALL)).gpu_uuids == ("GPU-a",)
    assert decide((A,), worker("box", SMALL), worker="local").gpu_uuids == ("GPU-a",)


def test_any_machine_with_the_tightest_fit() -> None:
    assert decide((A,), worker("box", SMALL), worker="any").gpu_uuids == ("GPU-s",)
    assert decide((A,), worker("box", SMALL), worker="any", gb=10).gpu_uuids == ("GPU-a",)


def test_several_gpus_are_never_spread_over_machines() -> None:
    apart = decide((A,), worker("box", B), worker="any", gpu_count=2)
    assert apart.reason is BlockReason.NOT_ENOUGH_GPUS
    assert apart.details == {"gpus_needed": 2, "gpus_suitable": 1}
    together = decide((A,), worker("box", C, B), worker="any", gpu_count=2)
    assert together.gpu_uuids == ("GPU-b", "GPU-c")


def test_an_index_counts_on_each_machine() -> None:
    chosen = decide((A,), worker("box", B, C), worker="any", gpu=1)
    assert chosen.gpu_uuids == ("GPU-c",)


def test_machines_that_cannot_be_used() -> None:
    def why(*workers: WorkerTelemetry) -> Decision:
        return decide((A,), *workers, worker="box")

    assert why().reason is BlockReason.WORKER_UNAVAILABLE  # Removed since the job was submitted.
    offline = why(worker("box", B, freshness=Freshness.STALE))
    assert offline.reason is BlockReason.WORKER_UNAVAILABLE
    assert offline.details == {"worker": "box"}
    assert why(worker("box", B, enabled=False)).reason is BlockReason.WORKER_DISABLED


def test_a_dead_machine_does_not_hold_up_the_others() -> None:
    dead, off = worker("dead", B, freshness=Freshness.STALE), worker("off", D, enabled=False)
    assert decide((SMALL,), dead, off, worker="any").gpu_uuids == ("GPU-s",)
    refusal = decide((SMALL,), dead, off, worker="any", gb=10)
    assert refusal.reason is BlockReason.NO_ELIGIBLE_GPU
    assert [item.gpu for item in refusal.rejections] == ["GPU-s"]
    assert refusal.details["machines"] == [
        {"machine": "dead", "reason": "WORKER_UNAVAILABLE"},
        {"machine": "off", "reason": "WORKER_DISABLED"},
    ]
    # Another machine failing is news, though the reason stays the same.
    assert refusal.signature != decide((SMALL,), dead, worker="any", gb=10).signature
