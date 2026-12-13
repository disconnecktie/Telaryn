"""Add independent read-only MCP credential grants.

Revision ID: a109b010c003
Revises: a108b010c002
"""
from alembic import op
import sqlalchemy as sa

from app.db.types import UTCDateTime

revision = "a109b010c003"
down_revision = "a108b010c002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "mcp_grants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.Integer(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("issuer", sa.String(512), nullable=False),
        sa.Column("client_id", sa.String(200), nullable=False),
        sa.Column("resource", sa.String(512), nullable=False),
        sa.Column("scopes", sa.String(100), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("issued_at", UTCDateTime(), nullable=False),
        sa.Column("expires_at", UTCDateTime(), nullable=False),
        sa.Column("revoked_at", UTCDateTime(), nullable=True),
        sa.CheckConstraint("expires_at > issued_at", name="ck_mcp_grant_lifetime"),
        sa.CheckConstraint(
            "scopes IN ('projects:read', 'tickets:read', 'projects:read tickets:read')",
            name="ck_mcp_grant_read_scopes",
        ),
    )
    op.create_index("ix_mcp_grants_user_id", "mcp_grants", ["user_id"])
    op.create_index("ix_mcp_grants_workspace_id", "mcp_grants", ["workspace_id"])
    op.create_index("ix_mcp_grants_expires_at", "mcp_grants", ["expires_at"])
    op.create_index("ix_mcp_grants_token_hash", "mcp_grants", ["token_hash"], unique=True)


def downgrade():
    # Downgrade invalidates every MCP credential; no other tables change.
    op.drop_table("mcp_grants")
