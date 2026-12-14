"""Add bounded anonymous MCP login handoff transactions.

Revision ID: f53e137c9a24
Revises: e50e137c9a23
"""
from alembic import op
import sqlalchemy as sa

from app.db.types import UTCDateTime

revision = "f53e137c9a24"
down_revision = "e50e137c9a23"
branch_labels = None
depends_on = None


def upgrade():
    limit = op.create_table(
        "mcp_login_handoff_limit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.CheckConstraint("id = 1", name="ck_mcp_login_handoff_singleton"),
    )
    op.bulk_insert(limit, [{"id": 1}])
    op.create_table(
        "mcp_login_handoffs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("handle_hash", sa.String(64), nullable=False),
        sa.Column("browser_hash", sa.String(64), nullable=False),
        sa.Column("request_json", sa.Text(), nullable=False),
        sa.Column("issuer", sa.String(512), nullable=False),
        sa.Column("issued_at", UTCDateTime(), nullable=False),
        sa.Column("expires_at", UTCDateTime(), nullable=False),
        sa.CheckConstraint("expires_at > issued_at", name="ck_mcp_login_handoff_lifetime"),
    )
    op.create_index("ix_mcp_login_handoffs_handle_hash", "mcp_login_handoffs", ["handle_hash"], unique=True)
    op.create_index("ix_mcp_login_handoffs_expires_at", "mcp_login_handoffs", ["expires_at"])


def downgrade():
    op.drop_table("mcp_login_handoffs")
    op.drop_table("mcp_login_handoff_limit")
