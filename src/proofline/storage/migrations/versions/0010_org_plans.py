"""organizations: plan, plan_status, usd_cap, stripe_customer, stripe_subscription

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column("plan", sa.String(length=16), nullable=False, server_default="free"),
    )
    op.add_column("organizations", sa.Column("plan_status", sa.String(length=16), nullable=True))
    op.add_column("organizations", sa.Column("usd_cap", sa.Float(), nullable=True))
    op.add_column(
        "organizations", sa.Column("stripe_customer", sa.String(length=64), nullable=True)
    )
    op.add_column(
        "organizations", sa.Column("stripe_subscription", sa.String(length=64), nullable=True)
    )


def downgrade() -> None:
    for column in ("stripe_subscription", "stripe_customer", "usd_cap", "plan_status", "plan"):
        op.drop_column("organizations", column)
