"""Engine, transaction, and migration behaviour against a real SQLite file."""

import dataclasses
import os
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from gpuqueue.config import DatabaseConfig
from gpuqueue.database import Database
from gpuqueue.database.base import Base
from gpuqueue.database.engine import _alembic_config
from gpuqueue.domain import JobSpec, JobStatus
from gpuqueue.exceptions import DatabaseError, DatabaseIntegrityError, MigrationError

SPEC = JobSpec(command=("python", "a.py"))


def test_migrations_create_every_table_and_are_repeatable(database: Database) -> None:
    database.migrate()
    database.check()
    assert set(inspect(database.engine).get_table_names()) == {
        "alembic_version",
        *Base.metadata.tables,
    }


def test_migrations_match_the_models(database: Database) -> None:
    with database.engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []


def test_downgrade_removes_everything(database: Database) -> None:
    config = _alembic_config()
    with database.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "base")
    assert inspect(database.engine).get_table_names() == ["alembic_version"]


def test_upgrade_keeps_existing_reservations(database: Database, now: datetime) -> None:
    with database.write() as uow:
        uow.gpus.upsert(uuid="GPU-a", current_index=0, name="T", total_memory_mb=1000, now=now)
        attempt = uow.attempts.create(uow.jobs.create(SPEC, now=now).id, gpu_uuids=["GPU-a"])
        original = uow.reservations.create_pending(
            attempt_id=attempt.id,
            gpu_uuid="GPU-a",
            reserved_memory_mb=10,
            exclusive=False,
            now=now,
        )
    config = _alembic_config()
    with database.engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0001")
    with pytest.raises(DatabaseError, match="not up to date"):
        database.check()
    database.migrate()
    with database.read() as uow:
        assert uow.reservations.get(original.id) == original


def test_concurrent_migrations_are_serialised(database_config: DatabaseConfig) -> None:
    # Alembic's own context is process-global, so real contention needs separate processes.
    script = (
        "import sys; from gpuqueue.config import DatabaseConfig;"
        "from gpuqueue.database import Database;"
        "Database(DatabaseConfig(url=sys.argv[1])).migrate()"
    )
    processes = [
        subprocess.Popen([sys.executable, "-c", script, database_config.url]) for _ in range(4)
    ]
    assert [process.wait(timeout=60) for process in processes] == [0] * len(processes)
    database = Database(database_config)
    database.check()
    database.dispose()


def test_database_from_a_newer_version_is_refused(database: Database) -> None:
    with database.engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = '9999'"))
    with pytest.raises(MigrationError, match="newer version"):
        database.migrate()


def test_sqlite_is_configured_and_private(
    database: Database, database_config: DatabaseConfig
) -> None:
    with database.engine.connect() as connection:
        assert connection.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert connection.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert connection.execute(text("PRAGMA busy_timeout")).scalar() == 5000
    path = database_config.path
    assert path.parent.stat().st_mode & 0o777 == 0o700
    for file in path.parent.iterdir():
        assert file.stat().st_mode & 0o077 == 0, file


def test_loose_permissions_on_an_existing_file_are_tightened(tmp_path: Path) -> None:
    path = tmp_path / "g.db"
    path.touch()
    path.chmod(0o644)
    Database(DatabaseConfig(url=f"sqlite:///{path}")).dispose()
    assert path.stat().st_mode & 0o777 == 0o600


def test_unusable_path_is_reported(tmp_path: Path) -> None:
    (tmp_path / "file").touch()
    with pytest.raises(DatabaseError, match="Cannot open database file"):
        Database(DatabaseConfig(url=f"sqlite:///{tmp_path}/file/g.db"))


def test_failed_unit_of_work_leaves_nothing_behind(database: Database, now: datetime) -> None:
    def fail() -> None:
        with database.write() as uow:
            uow.jobs.create(SPEC, now=now)
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        fail()
    with database.read() as uow:
        assert uow.jobs.list().total == 0


def test_read_units_of_work_cannot_write(database: Database, now: datetime) -> None:
    with pytest.raises(DatabaseError, match="readonly"), database.read() as uow:
        uow.jobs.create(SPEC, now=now)
    # The connection returns to the pool and must be writable again.
    with database.write() as uow:
        uow.jobs.create(SPEC, now=now)


def test_foreign_keys_are_enforced(database: Database) -> None:
    with pytest.raises(DatabaseIntegrityError), database.write() as uow:
        uow.jobs._session.execute(
            text(
                "INSERT INTO job_attempts (id, job_id, attempt_number, status) "
                "VALUES ('a', 'missing', 1, 'SCHEDULED')"
            )
        )


def test_errors_do_not_quote_parameters(database: Database, now: datetime) -> None:
    spec = JobSpec(command=("python",), environment={"HF_TOKEN": "hunter2"})
    with pytest.raises(DatabaseError) as caught, database.read() as uow:
        uow.jobs.create(spec, now=now)
    assert "hunter2" not in f"{caught.value}{caught.value.__cause__}"


def test_datetimes_round_trip_in_utc_and_must_be_aware(database: Database, now: datetime) -> None:
    elsewhere = now.astimezone(timezone(timedelta(hours=4)))
    with database.write() as uow:
        job_id = uow.jobs.create(SPEC, now=elsewhere).id
    with database.read() as uow:
        created_at = uow.jobs.get(job_id).created_at
    assert created_at == now
    assert created_at.utcoffset() == timedelta(0)

    with pytest.raises(DatabaseError, match="timezone-aware"), database.write() as uow:
        uow.jobs.create(SPEC, now=now.replace(tzinfo=None))


def test_opening_waits_for_a_lock_that_prevents_wal_mode(database_config: DatabaseConfig) -> None:
    """Regression: SQLite ignores its busy timeout while switching to WAL mode."""
    path = database_config.path
    path.parent.mkdir()
    blocker = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    blocker.execute("BEGIN EXCLUSIVE")

    impatient = Database(database_config.model_copy(update={"busy_timeout_ms": 0}))
    with pytest.raises(MigrationError, match="locked"):
        impatient.migrate()
    impatient.dispose()

    release = threading.Timer(0.2, blocker.execute, ["ROLLBACK"])
    release.start()
    patient = Database(database_config)
    patient.migrate()
    patient.check()
    patient.dispose()
    release.join()
    blocker.close()


def test_a_blocked_writer_times_out(database_config: DatabaseConfig, now: datetime) -> None:
    impatient = Database(database_config.model_copy(update={"busy_timeout_ms": 0}))
    impatient.migrate()
    with impatient.write():
        with impatient.read() as uow:  # Readers are never blocked by a writer.
            assert uow.jobs.list().total == 0
        with pytest.raises(DatabaseError, match="locked"), impatient.write():
            pass
    impatient.dispose()


def test_concurrent_read_modify_write_loses_nothing(database: Database, now: datetime) -> None:
    workers, rounds = 8, 10
    barrier = threading.Barrier(workers)
    with database.write() as uow:
        uow.settings.set("counter", 0, now=now)

    def work() -> None:
        barrier.wait()
        for _ in range(rounds):
            with database.write() as uow:
                uow.settings.set("counter", uow.settings.get("counter") + 1, now=now)

    with ThreadPoolExecutor(workers) as pool:
        for future in [pool.submit(work) for _ in range(workers)]:
            future.result()
    with database.read() as uow:
        assert uow.settings.get("counter") == workers * rounds


def test_jobs_survive_an_abrupt_process_exit(database_config: DatabaseConfig) -> None:
    script = """
import os, sys
from datetime import UTC, datetime
from gpuqueue.config import DatabaseConfig
from gpuqueue.database import Database
from gpuqueue.domain import JobSpec

database = Database(DatabaseConfig(url=sys.argv[1]))
database.migrate()
with database.write() as uow:
    job = uow.jobs.create(JobSpec(command=("python", "a.py")), now=datetime.now(UTC))
print(job.id, flush=True)
context = database.write()
context.__enter__().jobs.create(JobSpec(command=("lost",)), now=datetime.now(UTC))
os.kill(os.getpid(), 9)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, database_config.url],
        capture_output=True,
        text=True,
        check=False,
        env=dict(os.environ),
    )
    assert result.returncode == -9, result.stderr

    database = Database(database_config)
    database.migrate()
    with database.read() as uow:
        page = uow.jobs.list()
    database.dispose()
    assert [job.id for job in page.items] == [result.stdout.strip()]
    assert page.items[0].status is JobStatus.QUEUED


def test_upgrade_from_0_3_keeps_the_gpu_of_each_attempt(database: Database, now: datetime) -> None:
    config = _alembic_config()

    def migrate(change: Callable[..., None], revision: str) -> None:
        with database.engine.begin() as connection:
            config.attributes["connection"] = connection
            change(config, revision)

    with database.write() as uow:
        for index, uuid in enumerate(("GPU-a", "GPU-b")):
            uow.gpus.upsert(uuid=uuid, current_index=index, name="T", total_memory_mb=9, now=now)
        job_id = uow.jobs.create(SPEC, now=now).id
        kept = uow.attempts.create(job_id, gpu_uuids=["GPU-a"])
        other = uow.attempts.create(uow.jobs.create(SPEC, now=now).id, gpu_uuids=[])
    with database.engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM workers")).scalar() == 0
    migrate(command.downgrade, "0004")
    with database.engine.connect() as connection:
        rows = connection.execute(text("SELECT gpu_uuid FROM job_attempts")).scalars()
        assert set(rows) == {"GPU-a", None}
    migrate(command.upgrade, "head")
    with database.write() as uow:
        assert uow.attempts.get(kept.id) == kept
        assert uow.attempts.get(other.id) == other
        assert uow.jobs.get(job_id).spec.group is None
    # The index that allows one attempt in progress per job must have survived.
    with pytest.raises(IntegrityError), database.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO job_attempts (id, job_id, attempt_number, status, gpu_uuids_json) "
                "VALUES ('x', :job, 2, 'RUNNING', '[]')"
            ),
            {"job": job_id},
        )


def test_downgrade_refuses_while_workers_have_jobs(database: Database, now: datetime) -> None:
    with database.write() as uow:
        uow.workers.register("box", token_hash=f"{1:064}", now=now)
        uow.gpus.upsert(
            uuid="GPU-a", current_index=0, name="T", total_memory_mb=9, now=now, worker="box"
        )
        attempt = uow.attempts.create(uow.jobs.create(SPEC, now=now).id, gpu_uuids=["GPU-a"])
    config = _alembic_config()

    def downgrade() -> None:
        with database.engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0005")

    with pytest.raises(RuntimeError, match="assigned to workers"):
        downgrade()
    with database.read() as uow:
        assert uow.attempts.get(attempt.id).worker == "box"
        assert uow.workers.get("box").name == "box"
    with database.engine.begin() as connection:
        connection.execute(text("UPDATE job_attempts SET status = 'COMPLETED'"))
    downgrade()


def test_upgrade_from_0_5_keeps_jobs(database: Database, now: datetime) -> None:
    config = _alembic_config()

    def migrate(change: Callable[..., None], revision: str) -> None:
        with database.engine.begin() as connection:
            config.attributes["connection"] = connection
            change(config, revision)

    with database.write() as uow:
        job = uow.jobs.create(SPEC, now=now, submitted_by="alice")
        attempt = uow.attempts.create(job.id, gpu_uuids=[])
    migrate(command.downgrade, "0006")
    migrate(command.upgrade, "head")
    with database.read() as uow:
        assert uow.jobs.get(job.id) == dataclasses.replace(job, submitted_by=None)
        assert uow.attempts.get(attempt.id) == attempt
