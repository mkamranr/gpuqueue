import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from itertools import pairwise

import pytest

from gpuqueue.database import Database, UnitOfWork
from gpuqueue.database.models import ResourceReservationRow
from gpuqueue.domain import (
    AttemptStatus,
    EventType,
    ExecutionPolicy,
    JobPriority,
    JobSpec,
    JobStatus,
    LogStream,
    Reservation,
    ReservationStatus,
    ResourceRequest,
)
from gpuqueue.exceptions import (
    ConflictError,
    DatabaseIntegrityError,
    InvalidTransitionError,
    NotFoundError,
    ReservationConflictError,
    StaleStateError,
)

GPU = "GPU-aaaa"
OTHER_GPU = "GPU-bbbb"


def spec(priority: JobPriority = JobPriority.NORMAL) -> JobSpec:
    return JobSpec(command=("python", "a.py"), priority=priority)


def add_gpu(uow: UnitOfWork, now: datetime, uuid: str = GPU, index: int = 0) -> None:
    uow.gpus.upsert(uuid=uuid, current_index=index, name="Test GPU", total_memory_mb=24576, now=now)


def add_attempt(uow: UnitOfWork, now: datetime, gpu_uuid: str = GPU) -> str:
    return uow.attempts.create(uow.jobs.create(spec(), now=now).id, gpu_uuids=[gpu_uuid]).id


def reserve(
    uow: UnitOfWork, now: datetime, attempt_id: str, *, exclusive: bool = False, gpu: str = GPU
) -> Reservation:
    return uow.reservations.create_pending(
        attempt_id=attempt_id,
        gpu_uuid=gpu,
        reserved_memory_mb=1024,
        exclusive=exclusive,
        now=now,
    )


class TestJobs:
    def test_round_trip_preserves_the_whole_spec(self, database: Database, now: datetime) -> None:
        full = JobSpec(
            name="video",
            command=("python", "generate.py", "--prompt", "a; rm -rf / $(x) é"),
            working_dir="/workspace",
            resources=ResourceRequest(gpu=(0, GPU), vram_gb=12.5, cpu_cores=4, exclusive=True),
            priority=JobPriority.HIGH,
            execution=ExecutionPolicy(timeout_seconds=60, retries=2, termination_grace_seconds=5),
            environment={"PYTHONUNBUFFERED": "1"},
            metadata={"nested": {"list": [1, None, True]}},
        )
        with database.write() as uow:
            created = uow.jobs.create(full, now=now)
        with database.read() as uow:
            loaded = uow.jobs.get(created.id)

        assert loaded == created
        assert loaded.spec == full
        assert loaded.status is JobStatus.QUEUED

    def test_missing_job(self, database: Database, now: datetime) -> None:
        with database.write() as uow:
            with pytest.raises(NotFoundError):
                uow.jobs.get("missing")
            with pytest.raises(NotFoundError):
                uow.jobs.transition(
                    "missing", expected=JobStatus.QUEUED, target=JobStatus.WAITING, now=now
                )

    def test_list_filters_and_pages_newest_first(self, database: Database, now: datetime) -> None:
        with database.write() as uow:
            ids = [
                uow.jobs.create(
                    spec(JobPriority.HIGH if i == 0 else JobPriority.LOW),
                    now=now + timedelta(seconds=i),
                ).id
                for i in range(5)
            ]
            uow.jobs.transition(
                ids[1], expected=JobStatus.QUEUED, target=JobStatus.CANCELLED, now=now
            )
        with database.read() as uow:
            page = uow.jobs.list(limit=2, offset=1)
            assert [job.id for job in page.items] == [ids[3], ids[2]]
            assert (page.total, page.limit, page.offset) == (5, 2, 1)
            assert [j.id for j in uow.jobs.list(priority=JobPriority.HIGH).items] == [ids[0]]
            assert [j.id for j in uow.jobs.list(statuses=[JobStatus.CANCELLED]).items] == [ids[1]]
            between = uow.jobs.list(created_after=now, created_before=now + timedelta(seconds=3))
            assert [job.id for job in between.items] == [ids[2], ids[1]]

    @pytest.mark.parametrize(("limit", "offset"), [(0, 0), (501, 0), (1, -1)])
    def test_list_is_bounded(self, database: Database, limit: int, offset: int) -> None:
        with database.read() as uow, pytest.raises(ValueError, match="must"):
            uow.jobs.list(limit=limit, offset=offset)

    def test_queue_order_is_priority_then_fifo_then_id(
        self, database: Database, now: datetime
    ) -> None:
        later = now + timedelta(seconds=1)
        with database.write() as uow:
            low = uow.jobs.create(spec(JobPriority.LOW), now=now).id
            newer = uow.jobs.create(spec(), now=later).id
            tied = sorted(uow.jobs.create(spec(), now=now).id for _ in range(3))
            critical = uow.jobs.create(spec(JobPriority.CRITICAL), now=later).id
        with database.read() as uow:
            queue = uow.jobs.list_by_status([JobStatus.QUEUED, JobStatus.WAITING])
        assert [job.id for job in queue] == [critical, *tied, newer, low]

    def test_transitions_maintain_timestamps_and_error(
        self, database: Database, now: datetime
    ) -> None:
        times = [now + timedelta(seconds=i) for i in range(8)]
        path = [
            JobStatus.QUEUED,
            JobStatus.SCHEDULED,
            JobStatus.STARTING,
            JobStatus.RUNNING,
            JobStatus.FAILED,
        ]
        with database.write() as uow:
            job = uow.jobs.create(spec(), now=now)
            for i, (expected, target) in enumerate(pairwise(path), start=1):
                job = uow.jobs.transition(
                    job.id,
                    expected=expected,
                    target=target,
                    now=times[i],
                    error_message="exit 1" if target is JobStatus.FAILED else None,
                )
            assert (job.started_at, job.finished_at) == (times[3], times[4])
            assert job.updated_at == times[4]
            assert job.error_message == "exit 1"

            job = uow.jobs.transition(
                job.id,
                expected=JobStatus.FAILED,
                target=JobStatus.RETRY_WAIT,
                now=times[5],
                retry_at=times[5],
            )
            assert job.finished_at is None
            assert job.error_message == "exit 1"

    def test_illegal_and_stale_transitions_change_nothing(
        self, database: Database, now: datetime
    ) -> None:
        with database.write() as uow:
            job = uow.jobs.create(spec(), now=now)
            with pytest.raises(InvalidTransitionError):
                uow.jobs.transition(
                    job.id, expected=JobStatus.QUEUED, target=JobStatus.RUNNING, now=now
                )
            with pytest.raises(StaleStateError):
                uow.jobs.transition(
                    job.id, expected=JobStatus.WAITING, target=JobStatus.SCHEDULED, now=now
                )
        with database.read() as uow:
            assert uow.jobs.get(job.id) == job

    def test_only_one_of_many_competing_transitions_wins(
        self, database: Database, now: datetime
    ) -> None:
        with database.write() as uow:
            job_id = uow.jobs.create(spec(), now=now).id
        barrier = threading.Barrier(8)

        def claim() -> bool:
            barrier.wait()
            try:
                with database.write() as uow:
                    uow.jobs.transition(
                        job_id, expected=JobStatus.QUEUED, target=JobStatus.SCHEDULED, now=now
                    )
            except StaleStateError:
                return False
            return True

        with ThreadPoolExecutor(8) as pool:
            results = [future.result() for future in [pool.submit(claim) for _ in range(8)]]
        assert results.count(True) == 1

    def test_progress(self, database: Database, now: datetime) -> None:
        with database.write() as uow:
            job_id = uow.jobs.create(spec(), now=now).id
            job = uow.jobs.set_progress(job_id, percent=50, message="halfway", now=now)
            assert (job.progress_percent, job.progress_message) == (50, "halfway")
            assert job.progress_updated_at == now
            assert job.status is JobStatus.QUEUED
            with pytest.raises(ValueError, match="between"):
                uow.jobs.set_progress(job_id, percent=101, message=None, now=now)
            with pytest.raises(ValueError, match="exceed"):
                uow.jobs.set_progress(job_id, percent=None, message="x" * 501, now=now)

    def test_count_by_status_includes_zeroes(self, database: Database, now: datetime) -> None:
        with database.write() as uow:
            uow.jobs.create(spec(), now=now)
            counts = uow.jobs.count_by_status()
        assert counts[JobStatus.QUEUED] == 1
        assert counts[JobStatus.RUNNING] == 0
        assert set(counts) == set(JobStatus)


class TestAttempts:
    def test_numbering_and_history(self, database: Database, now: datetime) -> None:
        with database.write() as uow:
            job_id = uow.jobs.create(spec(), now=now).id
            first = uow.attempts.create(job_id, gpu_uuids=[GPU])
            with pytest.raises(ConflictError, match="in progress"):
                uow.attempts.create(job_id, gpu_uuids=[GPU])

            uow.attempts.transition(
                first.id,
                expected=AttemptStatus.SCHEDULED,
                target=AttemptStatus.STARTING,
                now=now,
            )
            running = uow.attempts.record_process(
                first.id, pid=10, pgid=10, process_start_identity="boot:123", now=now
            )
            assert (running.pid, running.pgid, running.started_at) == (10, 10, now)
            with pytest.raises(ConflictError, match="already has a process"):
                uow.attempts.record_process(
                    first.id, pid=11, pgid=11, process_start_identity=None, now=now
                )
            failed = uow.attempts.transition(
                first.id,
                expected=AttemptStatus.STARTING,
                target=AttemptStatus.FAILED,
                now=now,
                exit_code=1,
                error_message="crashed",
            )
            second = uow.attempts.create(job_id, gpu_uuids=[OTHER_GPU])

            assert (first.attempt_number, second.attempt_number) == (1, 2)
            assert (failed.exit_code, failed.finished_at) == (1, now)
            assert uow.attempts.list_for_job(job_id) == [failed, second]
            assert uow.attempts.latest_for_job(job_id) == second
            assert uow.attempts.list_in_progress() == [second]

    def test_process_requires_starting_state(self, database: Database, now: datetime) -> None:
        with database.write() as uow:
            attempt_id = add_attempt(uow, now)
            with pytest.raises(StaleStateError):
                uow.attempts.record_process(
                    attempt_id, pid=1, pgid=1, process_start_identity=None, now=now
                )

    def test_outcome_requires_terminal_state(self, database: Database, now: datetime) -> None:
        with database.write() as uow:
            attempt_id = add_attempt(uow, now)
            with pytest.raises(ValueError, match="terminal"):
                uow.attempts.transition(
                    attempt_id,
                    expected=AttemptStatus.SCHEDULED,
                    target=AttemptStatus.STARTING,
                    now=now,
                    exit_code=0,
                )

    def test_unknown_job(self, database: Database) -> None:
        with database.write() as uow, pytest.raises(NotFoundError):
            uow.attempts.create("missing", gpu_uuids=[])


class TestGPUs:
    def test_rediscovery_updates_but_keeps_operator_choice(
        self, database: Database, now: datetime
    ) -> None:
        later = now + timedelta(minutes=1)
        with database.write() as uow:
            add_gpu(uow, now, index=0)
            add_gpu(uow, now, OTHER_GPU, index=1)
            assert uow.gpus.set_enabled(GPU, enabled=False).enabled is False
        with database.write() as uow:
            add_gpu(uow, later, index=2)
        with database.read() as uow:
            device = uow.gpus.get(GPU)
            assert (device.current_index, device.enabled, device.last_seen_at) == (2, False, later)
            assert [gpu.uuid for gpu in uow.gpus.list()] == [OTHER_GPU, GPU]

    def test_unknown_gpu(self, database: Database) -> None:
        with database.write() as uow, pytest.raises(NotFoundError):
            uow.gpus.set_enabled("GPU-none", enabled=True)


class TestReservations:
    def test_lifecycle(self, database: Database, now: datetime) -> None:
        later = now + timedelta(seconds=5)
        with database.write() as uow:
            add_gpu(uow, now)
            attempt_id = add_attempt(uow, now)
            reservation = reserve(uow, now, attempt_id)
            assert reservation.status is ReservationStatus.PENDING
            assert reservation.job_id == uow.attempts.get(attempt_id).job_id
            for expected, target in [
                (ReservationStatus.PENDING, ReservationStatus.ACTIVE),
                (ReservationStatus.ACTIVE, ReservationStatus.RELEASING),
            ]:
                uow.reservations.transition(
                    reservation.id, expected=expected, target=target, now=now
                )
                # Requesting release is not release: capacity stays blocked.
                assert [r.id for r in uow.reservations.list_held()] == [reservation.id]
            released = uow.reservations.transition(
                reservation.id,
                expected=ReservationStatus.RELEASING,
                target=ReservationStatus.RELEASED,
                now=later,
            )
            assert released.released_at == later
            assert uow.reservations.list_held() == []
            assert uow.reservations.list_held_for_attempt(attempt_id) == []
            assert uow.reservations.get(reservation.id) == released

    def test_unknown_memory_stays_unknown(self, database: Database, now: datetime) -> None:
        with database.write() as uow:
            add_gpu(uow, now)
            reservation = uow.reservations.create_pending(
                attempt_id=add_attempt(uow, now),
                gpu_uuid=GPU,
                reserved_memory_mb=None,
                exclusive=True,
                now=now,
            )
        assert reservation.reserved_memory_mb is None

    def test_zero_memory_is_rejected(self, database: Database, now: datetime) -> None:
        with pytest.raises(DatabaseIntegrityError), database.write() as uow:
            add_gpu(uow, now)
            uow.reservations.create_pending(
                attempt_id=add_attempt(uow, now),
                gpu_uuid=GPU,
                reserved_memory_mb=0,
                exclusive=False,
                now=now,
            )

    @pytest.mark.parametrize(
        ("held", "requested", "allowed"),
        [(False, False, True), (False, True, False), (True, False, False), (True, True, False)],
    )
    def test_exclusivity(
        self, database: Database, now: datetime, held: bool, requested: bool, allowed: bool
    ) -> None:
        with database.write() as uow:
            add_gpu(uow, now)
            add_gpu(uow, now, OTHER_GPU, index=1)
            reserve(uow, now, add_attempt(uow, now), exclusive=held)
            second = add_attempt(uow, now)
            if allowed:
                reserve(uow, now, second, exclusive=requested)
            else:
                with pytest.raises(ReservationConflictError):
                    reserve(uow, now, second, exclusive=requested)
            # Another GPU is unaffected.
            elsewhere = add_attempt(uow, now, OTHER_GPU)
            reserve(uow, now, elsewhere, exclusive=True, gpu=OTHER_GPU)

    def test_invalid_claims(self, database: Database, now: datetime) -> None:
        with database.write() as uow:
            add_gpu(uow, now)
            add_gpu(uow, now, OTHER_GPU, index=1)
            attempt_id = add_attempt(uow, now)
            with pytest.raises(NotFoundError):
                reserve(uow, now, attempt_id, gpu="GPU-none")
            with pytest.raises(ReservationConflictError, match="not assigned"):
                reserve(uow, now, attempt_id, gpu=OTHER_GPU)
            reserve(uow, now, attempt_id)
            with pytest.raises(ReservationConflictError, match="already holds"):
                reserve(uow, now, attempt_id)
            finished = add_attempt(uow, now)
            uow.attempts.transition(
                finished,
                expected=AttemptStatus.SCHEDULED,
                target=AttemptStatus.INTERRUPTED,
                now=now,
            )
            with pytest.raises(ReservationConflictError, match="finished"):
                reserve(uow, now, finished)

    def test_concurrent_exclusive_claims_have_one_winner(
        self, database: Database, now: datetime
    ) -> None:
        with database.write() as uow:
            add_gpu(uow, now)
            attempts = [add_attempt(uow, now) for _ in range(8)]
        barrier = threading.Barrier(len(attempts))

        def claim(attempt_id: str) -> bool:
            barrier.wait()
            try:
                with database.write() as uow:
                    reserve(uow, now, attempt_id, exclusive=True)
            except ReservationConflictError:
                return False
            return True

        with ThreadPoolExecutor(len(attempts)) as pool:
            results = list(pool.map(claim, attempts))
        assert results.count(True) == 1
        with database.read() as uow:
            assert len(uow.reservations.list_held(gpu_uuid=GPU)) == 1

    @pytest.mark.parametrize("same_attempt", [True, False])
    def test_constraints_back_up_the_repository(
        self, database: Database, now: datetime, same_attempt: bool
    ) -> None:
        """Bypass the repository's checks to prove the indexes hold on their own."""
        with pytest.raises(DatabaseIntegrityError), database.write() as uow:
            add_gpu(uow, now)
            first = reserve(uow, now, add_attempt(uow, now), exclusive=not same_attempt)
            other = first.attempt_id if same_attempt else add_attempt(uow, now)
            uow.reservations._session.add(
                ResourceReservationRow(
                    id="duplicate",
                    job_id=first.job_id,
                    attempt_id=other,
                    gpu_uuid=GPU,
                    exclusive=not same_attempt,
                    status=ReservationStatus.PENDING,
                    created_at=now,
                )
            )
            uow.reservations._session.flush()


class TestEvents:
    def test_order_is_kept_for_identical_timestamps(
        self, database: Database, now: datetime
    ) -> None:
        kinds = [EventType.JOB_SUBMITTED, EventType.JOB_QUEUED, EventType.JOB_WAITING]
        with database.write() as uow:
            job_id = uow.jobs.create(spec(), now=now).id
            other_id = uow.jobs.create(spec(), now=now).id
            for kind in kinds:
                uow.events.append(job_id, kind, now=now, payload={"kind": kind.value})
            uow.events.append(other_id, EventType.JOB_SUBMITTED, now=now)
        with database.read() as uow:
            page = uow.events.list_for_job(job_id)
            assert [event.event_type for event in page.items] == kinds
            assert [event.sequence for event in page.items] == [1, 2, 3]
            assert page.items[0].payload == {"kind": "job.submitted"}
            tail = uow.events.list_for_job(job_id, limit=1, offset=2)
            assert (tail.total, tail.items[0].event_type) == (3, EventType.JOB_WAITING)

    def test_references_are_checked(self, database: Database, now: datetime) -> None:
        with database.write() as uow:
            job_id = uow.jobs.create(spec(), now=now).id
            foreign = add_attempt(uow, now)
            with pytest.raises(NotFoundError):
                uow.events.append("missing", EventType.JOB_QUEUED, now=now)
            with pytest.raises(ConflictError, match="does not belong"):
                uow.events.append(job_id, EventType.JOB_STARTED, now=now, attempt_id=foreign)


class TestLogs:
    def test_metadata(self, database: Database, now: datetime) -> None:
        with database.write() as uow:
            attempt_id = add_attempt(uow, now)
            for stream in LogStream:
                log = uow.logs.create(
                    attempt_id, stream, file_path=f"{attempt_id}/{stream}.log", now=now
                )
                uow.logs.set_size(log.id, size_bytes=42)
            logs = uow.logs.list_for_attempt(attempt_id)
        assert {log.stream for log in logs} == set(LogStream)
        assert {log.size_bytes for log in logs} == {42}

    def test_one_file_per_stream_inside_the_log_directory(
        self, database: Database, now: datetime
    ) -> None:
        with pytest.raises(DatabaseIntegrityError), database.write() as uow:
            attempt_id = add_attempt(uow, now)
            with pytest.raises(ValueError, match="log paths"):
                uow.logs.create(attempt_id, LogStream.STDOUT, file_path="../x", now=now)
            uow.logs.create(attempt_id, LogStream.STDOUT, file_path="a", now=now)
            uow.logs.create(attempt_id, LogStream.STDOUT, file_path="b", now=now)


class TestSettings:
    def test_set_get_and_overwrite(self, database: Database, now: datetime) -> None:
        with database.write() as uow:
            uow.settings.set("a", {"x": 1}, now=now)
            uow.settings.set("a", None, now=now)
            uow.settings.set("b", [1], now=now)
            assert uow.settings.get("a") is None
            assert uow.settings.all() == {"a": None, "b": [1]}
            with pytest.raises(NotFoundError):
                uow.settings.get("missing")
