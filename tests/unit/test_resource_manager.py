"""Admission arithmetic. Unless stated otherwise: a 24576 MB GPU and a 1536 MB safety margin."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from gpuqueue.config import GPUConfig
from gpuqueue.core.resource_manager import (
    BlockReason,
    Decision,
    RejectionCode,
    ResourceManager,
)
from gpuqueue.domain import Reservation, ReservationStatus, ResourceRequest
from gpuqueue.hardware.models import DiscoveredGPU, GPUMetrics
from gpuqueue.telemetry import DeviceSnapshot, Freshness, HardwareSnapshot, TelemetryState

SAMPLED = datetime(2026, 1, 1, tzinfo=UTC)
BEFORE, AFTER = SAMPLED - timedelta(seconds=1), SAMPLED + timedelta(seconds=1)


def gpu(
    uuid: str = "GPU-a",
    index: int = 0,
    *,
    free: int | None = 24576,
    total: int = 24576,
    utilization: int | None = 0,
) -> DeviceSnapshot:
    return DeviceSnapshot(
        DiscoveredGPU(uuid, index, "Test", total),
        GPUMetrics(free_memory_mb=free, gpu_utilization_percent=utilization),
    )


def held(
    memory: int | None,
    *,
    activated: datetime | None = None,
    exclusive: bool = False,
    uuid: str = "GPU-a",
) -> Reservation:
    return Reservation(
        id="r",
        job_id="j",
        attempt_id="t",
        gpu_uuid=uuid,
        reserved_memory_mb=memory,
        exclusive=exclusive,
        status=ReservationStatus.ACTIVE if activated else ReservationStatus.PENDING,
        created_at=BEFORE,
        activated_at=activated,
        released_at=None,
    )


def decide(
    mb: int | None,
    *gpus: DeviceSnapshot,
    reservations: tuple[Reservation, ...] = (),
    disabled: tuple[str, ...] = (),
    freshness: Freshness = Freshness.FRESH,
    config: GPUConfig | None = None,
    **request: Any,
) -> Decision:
    return ResourceManager(config or GPUConfig()).decide(
        ResourceRequest(vram_gb=None if mb is None else mb / 1024, **request),
        telemetry=TelemetryState(freshness, HardwareSnapshot(SAMPLED, gpus)),
        enabled={item.device.uuid: item.device.uuid not in disabled for item in gpus},
        held=reservations,
    )


def codes(decision: Decision) -> list[RejectionCode]:
    assert decision.gpu_uuids == ()
    return [item.code for item in decision.rejections]


def fits(mb: int, **options: Any) -> bool:
    free = options.pop("free", 24576)
    return decide(mb, gpu(free=free), **options).gpu_uuids != ()


class TestMemory:
    def test_safety_margin_boundary(self) -> None:
        assert fits(8464, free=10000)
        assert not fits(8465, free=10000)

    def test_refusal_reports_the_figures(self) -> None:
        (rejection,) = decide(9000, gpu(free=10000)).rejections
        assert rejection.code is RejectionCode.INSUFFICIENT_MEMORY
        assert rejection.details == {"required_mb": 9000, "available_mb": 8464}

    def test_pending_reservation_is_subtracted(self) -> None:
        # 24576 - 10000 pending - 1536 margin = 13040
        assert fits(13040, reservations=(held(10000),))
        assert not fits(13041, reservations=(held(10000),))

    def test_active_allocation_is_not_subtracted_twice(self) -> None:
        """The process uses its 10000 MB, so free memory already excludes it."""
        options = {"free": 14576, "reservations": (held(10000, activated=BEFORE),)}
        assert fits(13040, **options)
        assert not fits(13041, **options)

    def test_process_started_after_the_sample_still_counts_as_pending(self) -> None:
        """9000 MB is used by someone else; the sample predates the managed process."""
        free = 24576 - 9000
        assert not fits(5000, free=free, reservations=(held(10000, activated=AFTER),))
        assert not fits(5000, free=free, reservations=(held(10000, activated=SAMPLED),))

    def test_memory_not_allocated_yet_is_not_given_away(self) -> None:
        """A running process declared 20000 MB but is still loading: the GPU looks empty."""
        reservations = (held(20000, activated=BEFORE),)
        assert fits(3040, free=24576, reservations=reservations)
        assert not fits(3041, free=24576, reservations=reservations)

    def test_unmanaged_usage_is_respected(self) -> None:
        assert not fits(10000, free=8000)

    def test_reservations_elsewhere_do_not_matter(self) -> None:
        assert fits(20000, reservations=(held(20000, uuid="GPU-other"),))

    def test_job_that_can_never_fit_is_distinguished(self) -> None:
        assert codes(decide(23041, gpu())) == [RejectionCode.EXCEEDS_CAPACITY]
        assert fits(23040)


class TestExclusivity:
    def test_exclusive_job_needs_an_unreserved_gpu(self) -> None:
        shared = (held(1, activated=BEFORE),)
        assert codes(decide(1, gpu(), reservations=shared, exclusive=True)) == [
            RejectionCode.IN_USE
        ]
        assert fits(1, exclusive=True)

    def test_exclusive_reservation_blocks_everyone(self) -> None:
        exclusive = (held(1, activated=BEFORE, exclusive=True),)
        for wants in (True, False):
            assert codes(decide(1, gpu(), reservations=exclusive, exclusive=wants)) == [
                RejectionCode.EXCLUSIVELY_RESERVED
            ]


class TestUnboundedJobs:
    allowed = GPUConfig(allow_unbounded_jobs=True, unbounded_min_free_gb=8)

    def test_held_unless_enabled(self) -> None:
        assert decide(None, gpu()).reason is BlockReason.UNBOUNDED_JOBS_DISABLED

    def test_needs_an_unreserved_gpu_with_enough_free_memory(self) -> None:
        assert decide(None, gpu(free=8192 + 1536), config=self.allowed).gpu_uuids == ("GPU-a",)
        assert codes(decide(None, gpu(free=8192 + 1535), config=self.allowed)) == [
            RejectionCode.INSUFFICIENT_MEMORY
        ]
        assert codes(decide(None, gpu(), config=self.allowed, reservations=(held(1),))) == [
            RejectionCode.IN_USE
        ]


class TestTelemetry:
    def test_stale_telemetry_prevents_admission(self) -> None:
        decision = decide(1, gpu(), freshness=Freshness.STALE)
        assert decision.gpu_uuids == ()
        assert decision.reason is BlockReason.TELEMETRY_STALE

    @pytest.mark.parametrize(
        ("state", "reason"),
        [
            (TelemetryState(Freshness.NONE, None), BlockReason.TELEMETRY_UNAVAILABLE),
            (
                TelemetryState(Freshness.FRESH, HardwareSnapshot(SAMPLED, backend_error="x")),
                BlockReason.GPU_BACKEND_UNAVAILABLE,
            ),
            (
                TelemetryState(Freshness.FRESH, HardwareSnapshot(SAMPLED)),
                BlockReason.NO_ELIGIBLE_GPU,
            ),
        ],
    )
    def test_nothing_to_schedule_on(self, state: TelemetryState, reason: BlockReason) -> None:
        decision = ResourceManager(GPUConfig()).decide(
            ResourceRequest(vram_gb=1), telemetry=state, enabled={}, held=[]
        )
        assert (decision.gpu_uuids, decision.reason) == ((), reason)

    def test_unknown_free_memory_is_not_zero_or_plenty(self) -> None:
        unreadable = DeviceSnapshot(gpu().device, None, "lost")
        assert codes(decide(1, gpu(free=None))) == [RejectionCode.UNREADABLE]
        assert codes(decide(1, unreadable)) == [RejectionCode.UNREADABLE]


class TestSelection:
    a, b = gpu("GPU-a", 0), gpu("GPU-b", 1)

    @pytest.mark.parametrize(
        ("selector", "chosen"),
        [
            ("auto", "GPU-a"),
            (1, "GPU-b"),
            ("GPU-b", "GPU-b"),
            ((1, "GPU-b"), "GPU-b"),
            ((7, 1), "GPU-b"),
        ],
    )
    def test_selectors(self, selector: Any, chosen: str) -> None:
        assert decide(1, self.a, self.b, gpu=selector).gpu_uuids == (chosen,)

    def test_missing_devices_are_named(self) -> None:
        decision = decide(1, self.a, gpu=(3, "GPU-x"))
        assert [(item.gpu, item.code) for item in decision.rejections] == [
            ("index 3", RejectionCode.NOT_DETECTED),
            ("GPU-x", RejectionCode.NOT_DETECTED),
        ]

    def test_disabled_gpu_is_skipped(self) -> None:
        assert decide(1, self.a, self.b, disabled=("GPU-a",)).gpu_uuids == ("GPU-b",)
        assert codes(decide(1, self.a, disabled=("GPU-a",))) == [RejectionCode.DISABLED]

    def test_prefers_unshared_then_tightest_then_least_busy_then_index(self) -> None:
        big, small = gpu("GPU-big", 0, free=48000, total=48000), gpu("GPU-small", 1)
        assert decide(1000, big, small).gpu_uuids == ("GPU-small",)
        shared = (held(1000, activated=BEFORE, uuid="GPU-small"),)
        assert decide(1000, big, small, reservations=shared).gpu_uuids == ("GPU-big",)

        busy, idle = gpu("GPU-1", 0, utilization=90), gpu("GPU-2", 1, utilization=5)
        assert decide(1000, busy, idle).gpu_uuids == ("GPU-2",)
        unknown = gpu("GPU-0", 0, utilization=None)
        assert decide(1000, unknown, idle).gpu_uuids == ("GPU-2",)
        assert decide(1000, self.b, self.a).gpu_uuids == ("GPU-a",)


def test_signature_ignores_changing_figures() -> None:
    one, two = decide(9000, gpu(free=5000)), decide(9000, gpu(free=5001))
    assert one != two
    assert one.signature == two.signature
    assert one.explain() == {
        "reason": "NO_ELIGIBLE_GPU",
        "gpus": [
            {
                "gpu": "GPU-a",
                "code": "INSUFFICIENT_MEMORY",
                "required_mb": 9000,
                "available_mb": 3464,
            }
        ],
    }
