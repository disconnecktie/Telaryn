"""Add singleton MCP maintenance coordination.

Revision ID: b55e137c9a26
Revises: a54e137c9a25
"""
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa

from app.db.types import UTCDateTime

revision = "b55e137c9a26"
down_revision = "a54e137c9a25"
branch_labels = None
depends_on = None


def upgrade():
    table = op.create_table(
        "mcp_maintenance_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("next_due_at", UTCDateTime(), nullable=False),
        sa.Column("last_user_id", sa.Integer(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_mcp_maintenance_singleton"),
        sa.CheckConstraint("last_user_id >= 0", name="ck_mcp_maintenance_cursor"),
    )
    op.bulk_insert(table, [{"id": 1, "next_due_at": datetime(1970, 1, 1, tzinfo=timezone.utc),
                            "last_user_id": 0}])


def downgrade():
    op.drop_table("mcp_maintenance_state")
