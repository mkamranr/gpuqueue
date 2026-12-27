"""reservation activation time

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("resource_reservations", sa.Column("activated_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("resource_reservations", "activated_at")
