"""projects.tracker, tracker_sealed: where a project's approved bugs are filed

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("tracker", sa.JSON(), nullable=True))
    op.add_column("projects", sa.Column("tracker_sealed", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("projects", "tracker_sealed")
    op.drop_column("projects", "tracker")
