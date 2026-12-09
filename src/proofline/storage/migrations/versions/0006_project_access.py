"""projects.access_sealed, access_mode: how a project's tests sign in

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("access_sealed", sa.Text(), nullable=True))
    op.add_column("projects", sa.Column("access_mode", sa.String(length=10), nullable=True))


def downgrade() -> None:
    op.drop_column("projects", "access_mode")
    op.drop_column("projects", "access_sealed")
