"""retry time

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op

from gpuqueue.database.base import UTCDateTime

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("retry_at", UTCDateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("jobs", "retry_at")
