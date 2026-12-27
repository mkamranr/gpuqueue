"""initial schema

Revision ID: 0001
Revises: none
Create Date: 2026-12-26 12:50:03.102720
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "gpu_devices",
        sa.Column("uuid", sa.String(length=96), nullable=False),
        sa.Column("current_index", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("total_memory_mb", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "total_memory_mb > 0", name=op.f("ck_gpu_devices_total_memory_positive")
        ),
        sa.PrimaryKeyConstraint("uuid", name=op.f("pk_gpu_devices")),
    )
    op.create_table(
        "jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "QUEUED",
                "WAITING",
                "SCHEDULED",
                "STARTING",
                "RUNNING",
                "CANCELLING",
                "RETRY_WAIT",
                "COMPLETED",
                "FAILED",
                "CANCELLED",
                "TIMED_OUT",
                "INTERRUPTED",
                name="jobstatus",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("command_json", sa.JSON(), nullable=False),
        sa.Column("working_dir", sa.Text(), nullable=True),
        sa.Column("environment_json", sa.JSON(), nullable=False),
        sa.Column("resource_spec_json", sa.JSON(), nullable=False),
        sa.Column("execution_spec_json", sa.JSON(), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("progress_percent", sa.Float(), nullable=True),
        sa.Column("progress_message", sa.String(length=500), nullable=True),
        sa.Column("progress_updated_at", sa.DateTime(), nullable=True),
        sa.Column("result_json", sa.JSON(none_as_null=True), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "progress_percent BETWEEN 0 AND 100", name=op.f("ck_jobs_progress_range")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_jobs")),
    )
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_jobs_created_at"), ["created_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_jobs_priority"), ["priority"], unique=False)
        batch_op.create_index(batch_op.f("ix_jobs_status"), ["status"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_jobs_status_priority_created_at"),
            ["status", "priority", "created_at"],
            unique=False,
        )

    op.create_table(
        "system_settings",
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("value_json", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_system_settings")),
    )
    op.create_table(
        "job_attempts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "SCHEDULED",
                "STARTING",
                "RUNNING",
                "CANCELLING",
                "COMPLETED",
                "FAILED",
                "CANCELLED",
                "TIMED_OUT",
                "INTERRUPTED",
                name="attemptstatus",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("pid", sa.Integer(), nullable=True),
        sa.Column("pgid", sa.Integer(), nullable=True),
        sa.Column("process_start_identity", sa.String(length=255), nullable=True),
        sa.Column("gpu_uuid", sa.String(length=96), nullable=True),
        sa.Column("exit_code", sa.Integer(), nullable=True),
        sa.Column("termination_reason", sa.String(length=64), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "attempt_number >= 1", name=op.f("ck_job_attempts_attempt_number_positive")
        ),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], name=op.f("fk_job_attempts_job_id_jobs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_attempts")),
        sa.UniqueConstraint(
            "job_id", "attempt_number", name=op.f("uq_job_attempts_job_id_attempt_number")
        ),
    )
    with op.batch_alter_table("job_attempts", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_job_attempts_status"), ["status"], unique=False)
        batch_op.create_index(
            "uq_job_attempts_in_progress",
            ["job_id"],
            unique=True,
            sqlite_where=sa.text(
                "status NOT IN ('CANCELLED', 'COMPLETED', 'FAILED', 'INTERRUPTED', 'TIMED_OUT')"
            ),
        )

    op.create_table(
        "job_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("attempt_id", sa.String(length=36), nullable=True),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["attempt_id"], ["job_attempts.id"], name=op.f("fk_job_events_attempt_id_job_attempts")
        ),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], name=op.f("fk_job_events_job_id_jobs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_events")),
        sa.UniqueConstraint("job_id", "sequence", name=op.f("uq_job_events_job_id_sequence")),
    )
    with op.batch_alter_table("job_events", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_job_events_created_at"), ["created_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_job_events_event_type"), ["event_type"], unique=False)

    op.create_table(
        "job_logs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("attempt_id", sa.String(length=36), nullable=False),
        sa.Column(
            "stream",
            sa.Enum("stdout", "stderr", name="logstream", native_enum=False, length=32),
            nullable=False,
        ),
        sa.Column("file_path", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("size_bytes >= 0", name=op.f("ck_job_logs_size_non_negative")),
        sa.ForeignKeyConstraint(
            ["attempt_id"], ["job_attempts.id"], name=op.f("fk_job_logs_attempt_id_job_attempts")
        ),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], name=op.f("fk_job_logs_job_id_jobs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_logs")),
        sa.UniqueConstraint("attempt_id", "stream", name=op.f("uq_job_logs_attempt_id_stream")),
    )
    with op.batch_alter_table("job_logs", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_job_logs_job_id"), ["job_id"], unique=False)

    op.create_table(
        "resource_reservations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("attempt_id", sa.String(length=36), nullable=False),
        sa.Column("gpu_uuid", sa.String(length=96), nullable=False),
        sa.Column("reserved_memory_mb", sa.Integer(), nullable=True),
        sa.Column("exclusive", sa.Boolean(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "ACTIVE",
                "RELEASING",
                "RELEASED",
                name="reservationstatus",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("released_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint(
            "reserved_memory_mb > 0", name=op.f("ck_resource_reservations_reserved_memory_positive")
        ),
        sa.ForeignKeyConstraint(
            ["attempt_id"],
            ["job_attempts.id"],
            name=op.f("fk_resource_reservations_attempt_id_job_attempts"),
        ),
        sa.ForeignKeyConstraint(
            ["gpu_uuid"],
            ["gpu_devices.uuid"],
            name=op.f("fk_resource_reservations_gpu_uuid_gpu_devices"),
        ),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name=op.f("fk_resource_reservations_job_id_jobs")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_resource_reservations")),
    )
    with op.batch_alter_table("resource_reservations", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_resource_reservations_attempt_id"), ["attempt_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_resource_reservations_gpu_uuid"), ["gpu_uuid"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_resource_reservations_status"), ["status"], unique=False
        )
        batch_op.create_index(
            "uq_resource_reservations_held_attempt",
            ["attempt_id"],
            unique=True,
            sqlite_where=sa.text("status != 'RELEASED'"),
        )
        batch_op.create_index(
            "uq_resource_reservations_held_exclusive_gpu",
            ["gpu_uuid"],
            unique=True,
            sqlite_where=sa.text("exclusive = 1 AND status != 'RELEASED'"),
        )


def downgrade() -> None:
    # Dropping a table drops its indexes. Children go before the tables they reference.
    op.drop_table("resource_reservations")
    op.drop_table("job_logs")
    op.drop_table("job_events")
    op.drop_table("job_attempts")
    op.drop_table("system_settings")
    op.drop_table("jobs")
    op.drop_table("gpu_devices")
