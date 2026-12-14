"""Add short-lived MCP authorization codes.

Revision ID: b46e137c9a21
Revises: c7e137a94d62
"""
from alembic import op
import sqlalchemy as sa

from app.db.types import UTCDateTime

revision = "b46e137c9a21"
down_revision = "c7e137a94d62"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "mcp_authorization_codes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", sa.Integer(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("session_id", sa.Integer(), sa.ForeignKey("auth_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("issuer", sa.String(512), nullable=False),
        sa.Column("client_id", sa.String(200), nullable=False),
        sa.Column("resource", sa.String(512), nullable=False),
        sa.Column("redirect_uri", sa.String(2048), nullable=False),
        sa.Column("scopes", sa.String(100), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("code_challenge", sa.String(43), nullable=False),
        sa.Column("issued_at", UTCDateTime(), nullable=False),
        sa.Column("expires_at", UTCDateTime(), nullable=False),
        sa.Column("consumed_at", UTCDateTime(), nullable=True),
        sa.Column("revoked_at", UTCDateTime(), nullable=True),
        sa.CheckConstraint("expires_at > issued_at", name="ck_mcp_code_lifetime"),
        sa.CheckConstraint(
            "scopes IN ('projects:read', 'tickets:read', 'projects:read tickets:read')",
            name="ck_mcp_code_read_scopes",
        ),
    )
    for column in ("user_id", "workspace_id", "expires_at", "code_hash"):
        op.create_index("ix_mcp_authorization_codes_" + column,
                        "mcp_authorization_codes", [column], unique=column == "code_hash")


def downgrade():
    op.drop_table("mcp_authorization_codes")
