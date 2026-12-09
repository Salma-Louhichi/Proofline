"""audit_events: who did what, when, per organization (row-level security)

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import proofline.storage.models

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

APP_ROLE = "proofline_app"
POLICY = (
    "current_setting('app.scope', true) = 'system' OR org_id = current_setting('app.org_id', true)"
)


def upgrade() -> None:
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("org_id", sa.String(length=32), nullable=False),
        sa.Column("at", proofline.storage.models.UTCDateTime(), nullable=False),
        sa.Column("actor", sa.String(length=120), nullable=False),
        sa.Column("action", sa.String(length=48), nullable=False),
        sa.Column("target", sa.String(length=200), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_events_org_id", "audit_events", ["org_id"])
    op.create_index("ix_audit_events_at", "audit_events", ["at"])
    op.create_index("ix_audit_events_action", "audit_events", ["action"])
    if op.get_bind().dialect.name == "postgresql":
        # The same separation as every other organization table (migration 0005).
        # Append-only for the application: the default privileges of migration 0005
        # would also grant UPDATE and DELETE.
        op.execute(f"REVOKE UPDATE, DELETE ON audit_events FROM {APP_ROLE}")
        op.execute(f"GRANT SELECT, INSERT ON audit_events TO {APP_ROLE}")
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE audit_events_id_seq TO {APP_ROLE}")
        op.execute("ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON audit_events TO {APP_ROLE} "
            f"USING ({POLICY}) WITH CHECK ({POLICY})"
        )


def downgrade() -> None:
    op.drop_table("audit_events")
