"""organizations.notify_kind, notify_sealed: Slack or Teams messages

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("organizations", sa.Column("notify_kind", sa.String(length=10), nullable=True))
    op.add_column("organizations", sa.Column("notify_sealed", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("organizations", "notify_sealed")
    op.drop_column("organizations", "notify_kind")
