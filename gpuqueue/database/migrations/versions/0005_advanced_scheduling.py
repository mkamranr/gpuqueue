"""groups, several GPUs per attempt, pausing, and measured memory

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-27
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

_ENDED = "'CANCELLED', 'COMPLETED', 'FAILED', 'INTERRUPTED', 'TIMED_OUT'"
_ENDED_OR_PAUSED = "'CANCELLED', 'COMPLETED', 'FAILED', 'INTERRUPTED', 'PAUSED', 'TIMED_OUT'"


def upgrade() -> None:
    op.add_column("jobs", sa.Column("group_name", sa.String(64), nullable=True))
    op.create_index("ix_jobs_group_name", "jobs", ["group_name"])
    op.add_column(
        "job_attempts",
        sa.Column("gpu_uuids_json", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.execute(
        "UPDATE job_attempts SET gpu_uuids_json = json_array(gpu_uuid) WHERE gpu_uuid IS NOT NULL"
    )
    op.drop_column("job_attempts", "gpu_uuid")
    _replace_attempt_index(_ENDED_OR_PAUSED)
    op.add_column("resource_reservations", sa.Column("group_name", sa.String(64), nullable=True))
    op.add_column("resource_reservations", sa.Column("peak_memory_mb", sa.Integer(), nullable=True))
    _replace_reservation_index(["attempt_id", "gpu_uuid"])


def downgrade() -> None:
    """Lossy: only the first GPU of an attempt is kept, and paused jobs become interrupted.

    It fails, changing nothing, while a job holds several GPUs.
    """
    for table in ("jobs", "job_attempts"):
        op.execute(f"UPDATE {table} SET status = 'INTERRUPTED' WHERE status = 'PAUSED'")  # noqa: S608
        op.execute(f"UPDATE {table} SET status = 'RUNNING' WHERE status = 'PAUSING'")  # noqa: S608
    _replace_reservation_index(["attempt_id"])
    op.drop_column("resource_reservations", "peak_memory_mb")
    op.drop_column("resource_reservations", "group_name")
    _replace_attempt_index(_ENDED)
    op.add_column("job_attempts", sa.Column("gpu_uuid", sa.String(96), nullable=True))
    op.execute("UPDATE job_attempts SET gpu_uuid = json_extract(gpu_uuids_json, '$[0]')")
    op.drop_column("job_attempts", "gpu_uuids_json")
    op.drop_index("ix_jobs_group_name", "jobs")
    op.drop_column("jobs", "group_name")


def _replace_attempt_index(ended: str) -> None:
    op.drop_index("uq_job_attempts_in_progress", "job_attempts")
    op.create_index(
        "uq_job_attempts_in_progress",
        "job_attempts",
        ["job_id"],
        unique=True,
        sqlite_where=sa.text(f"status NOT IN ({ended})"),
    )


def _replace_reservation_index(columns: list[str]) -> None:
    op.drop_index("uq_resource_reservations_held_attempt", "resource_reservations")
    op.create_index(
        "uq_resource_reservations_held_attempt",
        "resource_reservations",
        columns,
        unique=True,
        sqlite_where=sa.text("status != 'RELEASED'"),
    )
