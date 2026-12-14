"""Add independent metadata-only MCP security events.

Revision ID: a54e137c9a25
Revises: f53e137c9a24
"""
from alembic import op
import sqlalchemy as sa

from app.db.types import UTCDateTime

revision = "a54e137c9a25"
down_revision = "f53e137c9a24"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "mcp_security_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event", sa.String(48), nullable=False),
        sa.Column("actor_kind", sa.String(24), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), nullable=True),
        sa.Column("subject_user_id", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.Integer(), nullable=True),
        sa.Column("client_id", sa.String(200), nullable=True),
        sa.Column("consent_id", sa.Integer(), nullable=True),
        sa.Column("code_id", sa.Integer(), nullable=True),
        sa.Column("grant_id", sa.Integer(), nullable=True),
        sa.Column("affected_count", sa.Integer(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint("actor_kind IN ('browser_user', 'public_client', 'administrator', 'maintenance', 'internal')",
                           name="ck_mcp_security_actor_kind"),
        sa.CheckConstraint("affected_count >= 0", name="ck_mcp_security_count"),
    )
    for column in ("event", "subject_user_id", "created_at"):
        op.create_index("ix_mcp_security_events_" + column, "mcp_security_events", [column])


def downgrade():
    # Explicit destructive downgrade of security history. Export/approve
    # under the final retention policy before any operational rollback.
    op.drop_table("mcp_security_events")
