"""projects.schedule, schedule_hour, last_scheduled_at: scheduled runs

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import proofline.storage.models

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("schedule", sa.String(length=10), nullable=True))
    op.add_column("projects", sa.Column("schedule_hour", sa.Integer(), nullable=True))
    op.add_column(
        "projects",
        sa.Column("last_scheduled_at", proofline.storage.models.UTCDateTime(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("projects", "last_scheduled_at")
    op.drop_column("projects", "schedule_hour")
    op.drop_column("projects", "schedule")
