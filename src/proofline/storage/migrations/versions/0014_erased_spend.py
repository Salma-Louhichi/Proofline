"""erased_spend: the month's model cost of deleted organizations (an amount only)

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import proofline.storage.models

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "erased_spend",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("at", proofline.storage.models.UTCDateTime(), nullable=False),
        sa.Column("usd", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("erased_spend")
