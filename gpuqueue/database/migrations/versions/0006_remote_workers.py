"""workers, and which one a GPU and an attempt belong to

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-27
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workers",
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=True),
        sa.Column("machine_id", sa.String(64), nullable=True),
        sa.Column("capabilities_json", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("name", name="pk_workers"),
        sa.UniqueConstraint("token_hash", name="uq_workers_token_hash"),
    )
    # Not foreign keys, because SQLite could not drop such columns again. Workers keep their row
    # when they are removed, so the names always refer to something.
    op.add_column("gpu_devices", sa.Column("worker", sa.String(64), nullable=True))
    op.add_column("job_attempts", sa.Column("worker", sa.String(64), nullable=True))


def downgrade() -> None:
    """Lossy: GPUs and attempts of workers look as if they were on the daemon's own machine.

    It fails, changing nothing, while a job is assigned to a worker.
    """
    ended = "'CANCELLED', 'COMPLETED', 'FAILED', 'INTERRUPTED', 'PAUSED', 'TIMED_OUT'"
    running = op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM job_attempts "  # noqa: S608
            f"WHERE worker IS NOT NULL AND status NOT IN ({ended})"
        )
    )
    if running:
        raise RuntimeError("jobs are assigned to workers; wait for them or cancel them first")
    op.drop_column("job_attempts", "worker")
    op.drop_column("gpu_devices", "worker")
    op.drop_table("workers")
