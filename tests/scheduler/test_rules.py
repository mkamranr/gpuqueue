"""Several GPUs per job, placement, quotas, and queue policies."""

from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ValidationError

from gpuqueue.config import GPUConfig, QuotaConfig, SchedulerConfig
from gpuqueue.core import JobManager, QueueView, ResourceManager
from gpuqueue.core.queue_rules import Hold, find_quota
from gpuqueue.domain import EventType, JobSpec, JobStatus
from gpuqueue.exceptions import InvalidJobError
from tests.scheduler.support import World

Configure = Callable[..., None]


@pytest.fixture
def configure(world: World) -> Configure:
    """Add GPUs and replace the scheduler with one that has other settings."""

    def apply(*gpus: str, **settings: Any) -> None:
        for uuid in gpus:
            world.provider.add_gpu(uuid)
        world.scheduler = world.new_scheduler(SchedulerConfig.model_validate(settings))

    return apply


def view(world: World, **settings: Any) -> QueueView:
    return QueueView(
        world.database,
        telemetry=world.telemetry.state,
        resources=ResourceManager(GPUConfig()),
        config=SchedulerConfig.model_validate(settings),
        hold=lambda: world.scheduler.hold,
        clock=world.clock.utc,
    )


class TestSeveralGPUs:
    def test_all_are_taken_together_or_none(self, world: World, configure: Configure) -> None:
        configure("GPU-a", "GPU-b", "GPU-c")
        blocker = world.submit(20, gpu="GPU-b")
        world.tick()
        three = world.submit(14, gpu_count=3)
        two = world.submit(10, gpu_count=2)
        assert world.tick() == [two]
        # By index, and with one reservation each.
        assert world.gpus_of(two) == ("GPU-a", "GPU-c")
        assert len(world.held()) == 3

        assert world.status(three) is JobStatus.WAITING
        with world.database.read() as uow:
            waiting = uow.events.latest(three, EventType.JOB_WAITING)
        assert waiting
        assert waiting.payload["reason"] == "NOT_ENOUGH_GPUS"
        assert (waiting.payload["gpus_needed"], waiting.payload["gpus_suitable"]) == (3, 2)
        assert [item["gpu"] for item in waiting.payload["gpus"]] == ["GPU-b"]

        world.finish(blocker)
        assert world.tick() == []
        world.finish(two)
        assert world.held() == []
        assert world.tick() == [three]

    def test_they_are_given_in_the_order_of_the_machine(
        self, world: World, configure: Configure
    ) -> None:
        world.provider.add_gpu("GPU-large", total_memory_mb=49152)
        configure("GPU-small")  # Fits more tightly, so it is chosen first.
        pair = world.submit(1, gpu_count=2)
        world.tick()
        assert world.gpus_of(pair) == ("GPU-large", "GPU-small")

    def test_memory_is_per_gpu(self, world: World, configure: Configure) -> None:
        configure("GPU-a", "GPU-b")
        world.submit(20, gpu_count=2)
        assert len(world.tick()) == 1
        small = world.submit(4)
        assert world.tick() == []
        assert world.status(small) is JobStatus.WAITING

    def test_the_least_used_are_chosen(self, world: World, configure: Configure) -> None:
        configure("GPU-a", "GPU-b", "GPU-c")
        world.submit(1, gpu="GPU-a")
        world.tick()
        pair = world.submit(1, gpu_count=2)
        world.tick()
        assert world.gpus_of(pair) == ("GPU-b", "GPU-c")

    @pytest.mark.parametrize("gpu", [0, "GPU-a", [0, 1]])
    def test_more_than_named(self, gpu: Any) -> None:
        with pytest.raises(ValidationError, match="gpu_count is 3"):
            JobSpec.model_validate({"command": ["x"], "resources": {"gpu": gpu, "gpu_count": 3}})


class TestPlacement:
    def place(self, world: World, placement: str) -> list[str | None]:
        """Run a job of the group and one of nobody, then two more of the group."""
        world.submit(2, group="g", gpu="GPU-b")
        world.submit(1, gpu="GPU-a")
        world.tick()
        jobs = [world.submit(1, group="g", placement=placement) for _ in range(2)]
        world.tick()
        return [world.gpu_of(job) for job in jobs]

    def test_pack(self, world: World, configure: Configure) -> None:
        configure("GPU-a", "GPU-b", "GPU-c")
        assert self.place(world, "pack") == ["GPU-b", "GPU-b"]

    def test_spread_prefers_but_does_not_insist(self, world: World, configure: Configure) -> None:
        configure("GPU-a", "GPU-b")
        # The second finds the group everywhere, and goes where there is less of it or less left.
        first, second = self.place(world, "spread")
        assert first == "GPU-a"
        assert second is not None

    def test_separate_waits(self, world: World, configure: Configure) -> None:
        configure("GPU-a", "GPU-b")
        assert self.place(world, "separate") == ["GPU-a", None]
        [item] = view(world).read(limit=9).waiting
        assert {found.code for found in item.decision.rejections} == {"SAME_GROUP"}

    def test_other_groups_do_not_matter(self, world: World, configure: Configure) -> None:
        configure("GPU-a")
        world.submit(1, group="other")
        world.submit(1)
        assert len(world.tick()) == 2
        assert world.tick() == []
        world.submit(1, group="g", placement="separate")
        assert len(world.tick()) == 1

    def test_needs_a_group(self) -> None:
        with pytest.raises(ValidationError, match="needs a group"):
            JobSpec.model_validate({"command": ["x"], "resources": {"placement": "pack"}})


class TestQuotas:
    @pytest.mark.parametrize(
        ("quota", "request_", "figures"),
        [
            ({"max_jobs": 2}, {}, ("max_jobs", 2, 2, 1)),
            ({"max_jobs": 2}, {"gpu_count": 2}, ("max_jobs", 2, 2, 1)),
            ({"max_vram_gb": 5}, {}, ("max_vram_gb", 5120, 4096, 2048)),
            ({"max_gpus": 5}, {"gpu_count": 2}, ("max_gpus", 5, 4, 2)),
            ({"max_vram_gb": 11}, {"gpu_count": 2}, ("max_vram_gb", 11264, 8192, 4096)),
        ],
    )
    def test_third_job_waits_for_its_own_group(
        self,
        world: World,
        configure: Configure,
        quota: dict[str, Any],
        request_: dict[str, Any],
        figures: tuple[Any, ...],
    ) -> None:
        configure("GPU-a", "GPU-b", quotas={"g": quota})
        jobs = [world.submit(2, group="g", **request_) for _ in range(3)]
        other = world.submit(2)
        assert world.tick() == [*jobs[:2], other]
        payload = world.last_payload(jobs[2])
        names = ("limit", "allowed", "in_use", "needed")
        assert tuple(payload.get(name) for name in names) == figures or (
            EventType.SCHEDULER_JOB_BYPASSED in world.events(jobs[2])
        )
        [item] = view(world, quotas={"g": quota}).read(limit=9).waiting
        assert item.decision.reason == "QUOTA_EXCEEDED"
        assert tuple(item.decision.details[name] for name in names) == figures

        count = len(world.events(jobs[2]))
        world.tick()
        assert len(world.events(jobs[2])) == count
        world.finish(jobs[0])
        assert world.tick() == [jobs[2]]

    def test_the_star_applies_to_each_other_group(self) -> None:
        listed, other = QuotaConfig(), QuotaConfig(max_jobs=1)
        quotas = {"listed": listed, "*": other}
        assert find_quota(quotas, "listed") is listed
        assert find_quota(quotas, "new") is other
        assert find_quota(quotas, None) is other
        assert find_quota({}, "new") is None

    def test_star_counts_groups_separately(self, world: World, configure: Configure) -> None:
        configure("GPU-a", quotas={"*": {"max_jobs": 1}})
        for group in ("a", "a", "b", None, None):
            world.submit(1, group=group)
        assert len(world.tick()) == 3

    @pytest.mark.parametrize(
        ("quota", "resources"),
        [
            ({"max_gpus": 1}, {"vram_gb": 1, "gpu_count": 2}),
            ({"max_vram_gb": 3}, {"vram_gb": 2, "gpu_count": 2}),
            ({"max_vram_gb": 3}, {}),
        ],
    )
    def test_impossible_jobs_are_refused(
        self, world: World, quota: dict[str, Any], resources: dict[str, Any]
    ) -> None:
        from gpuqueue.config import ExecutionConfig
        from gpuqueue.core import ProgressTokens

        manager = JobManager(
            world.database,
            execution=ExecutionConfig(),
            gpu=GPUConfig(allow_unbounded_jobs=True),
            quotas={"g": QuotaConfig(**quota)},
            progress_tokens=ProgressTokens(),
        )
        spec = {"command": ["x"], "group": "g", "resources": resources}
        with pytest.raises(InvalidJobError, match="resources"):
            manager.submit(JobSpec.model_validate(spec))
        manager.submit(JobSpec.model_validate(spec | {"group": "other"}))


class TestPolicies:
    def starve(self, world: World) -> tuple[str, str]:
        """Let a job hold most of the only GPU, a large one wait, and a small one come later."""
        holder = world.submit(12)
        world.tick()
        large = world.submit(16)
        world.tick()
        world.clock.advance(601)
        return holder, large

    def test_backfill_lets_small_jobs_pass(self, world: World, configure: Configure) -> None:
        configure("GPU-a")
        self.starve(world)
        small = world.submit(1)
        assert world.tick() == [small]

    def test_reserve_keeps_a_gpu_free(self, world: World, configure: Configure) -> None:
        configure("GPU-a", "GPU-b", policy="reserve")
        world.submit(12, gpu="GPU-b")
        world.submit(8, gpu="GPU-a")
        ending = world.submit(6, gpu="GPU-a")
        world.tick()
        large = world.submit(16)
        early = world.submit(1, gpu="GPU-b")
        assert world.tick() == [early]  # Not yet long enough.
        world.clock.advance(601)
        small, elsewhere = world.submit(1, gpu="GPU-b"), world.submit(1, gpu="GPU-a")
        assert world.tick() == [elsewhere]
        # The one with the least left to end. It stays the choice although that changes.
        assert world.scheduler.hold == Hold(large, ("GPU-b",))
        assert world.last_payload(large) == {"gpu_uuids": ["GPU-b"]}
        [first, second] = view(world, policy="reserve").read(limit=9).waiting
        assert (first.job.id, second.job.id) == (large, small)
        assert [item.code for item in second.decision.rejections] == ["KEPT_FREE"]
        # Now GPU-a would be the better choice.
        world.finish(elsewhere)
        world.finish(ending)
        count = len(world.events(large))
        assert world.tick() == []
        assert world.scheduler.hold == Hold(large, ("GPU-b",))
        assert len(world.events(large)) == count

    def test_reserve_ends_when_the_job_starts_or_goes(
        self, world: World, configure: Configure
    ) -> None:
        configure("GPU-a", policy="reserve")
        holder, large = self.starve(world)
        small = world.submit(1)
        assert world.tick() == []
        world.finish(holder)
        assert world.tick() == [large, small]
        assert world.scheduler.hold is None

        larger = world.submit(20)
        world.clock.advance(601)
        waiting = world.submit(1)
        assert world.tick() == []
        world.manager.cancel(larger)
        assert world.tick() == [waiting]

    def test_more_important_jobs_still_go_first(self, world: World, configure: Configure) -> None:
        configure("GPU-a", policy="reserve", aging_enabled=False)
        self.starve(world)
        world.submit(1)
        urgent = world.submit(1, priority="critical")
        assert world.tick() == [urgent]

    def test_reserve_for_several_gpus(self, world: World, configure: Configure) -> None:
        configure("GPU-a", "GPU-b", "GPU-c", policy="reserve", reserve_after_seconds=0)
        world.submit(20, gpu="GPU-a")
        world.submit(10, gpu="GPU-b")
        world.tick()
        pair = world.submit(16, gpu_count=2)
        single = world.submit(1)
        # The free GPU and the one that is closest to being free.
        assert world.tick() == [single]
        assert world.scheduler.hold == Hold(pair, ("GPU-c", "GPU-b"))
        assert world.gpu_of(single) == "GPU-a"

    @pytest.mark.parametrize("policy", ["reserve", "strict"])
    def test_hopeless_jobs_hold_nobody_up(
        self, world: World, configure: Configure, policy: str
    ) -> None:
        configure("GPU-a", policy=policy, reserve_after_seconds=0, quotas={"g": {"max_jobs": 1}})
        world.submit(1, group="g")
        world.tick()
        world.submit(100)
        world.submit(1, gpu="GPU-gone")
        world.submit(1, group="g")
        world.submit(1, gpu_count=2)
        fine = world.submit(1)
        assert world.tick() == [fine]

    @pytest.mark.parametrize("policy", ["reserve", "strict"])
    def test_memory_used_by_other_programs_holds_nobody_up(
        self, world: World, configure: Configure, policy: str
    ) -> None:
        configure(policy=policy, reserve_after_seconds=0)
        world.provider.add_gpu("GPU-a", used_memory_mb=12000)
        world.submit(1)
        world.tick()  # Its end will not be enough for the next one.
        world.submit(16)
        fine = world.submit(1)
        assert world.tick() == [fine]

    def test_strict_keeps_the_order(self, world: World, configure: Configure) -> None:
        configure("GPU-a", "GPU-b", policy="strict")
        holder = world.submit(12, gpu="GPU-a")
        world.tick()
        large = world.submit(16, gpu="GPU-a")
        small = world.submit(1, gpu="GPU-b")
        assert world.tick() == []
        assert world.last_payload(small)["reason"] == "BEHIND_ANOTHER_JOB"
        waiting = view(world, policy="strict").read(limit=9).waiting
        assert [item.decision.reason for item in waiting] == [
            "NO_ELIGIBLE_GPU",
            "BEHIND_ANOTHER_JOB",
        ]
        world.finish(holder)
        assert world.tick() == [large, small]
