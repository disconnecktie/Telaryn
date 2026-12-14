"""Add authenticated MCP consent transactions.

Revision ID: d47e137c9a22
Revises: b46e137c9a21
"""
from alembic import op
import sqlalchemy as sa

from app.db.types import UTCDateTime

revision = "d47e137c9a22"
down_revision = "b46e137c9a21"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "mcp_consents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("session_id", sa.Integer(), sa.ForeignKey("auth_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("issuer", sa.String(512), nullable=False),
        sa.Column("client_id", sa.String(200), nullable=False),
        sa.Column("resource", sa.String(512), nullable=False),
        sa.Column("redirect_uri", sa.String(2048), nullable=False),
        sa.Column("scopes", sa.String(100), nullable=False),
        sa.Column("oauth_state", sa.String(512), nullable=False),
        sa.Column("code_challenge", sa.String(43), nullable=False),
        sa.Column("handle_hash", sa.String(64), nullable=False),
        sa.Column("csrf_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("issued_at", UTCDateTime(), nullable=False),
        sa.Column("expires_at", UTCDateTime(), nullable=False),
        sa.Column("decided_at", UTCDateTime(), nullable=True),
        sa.Column("approved_workspace_id", sa.Integer(), sa.ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True),
        sa.CheckConstraint("expires_at > issued_at", name="ck_mcp_consent_lifetime"),
        sa.CheckConstraint("scopes IN ('projects:read', 'tickets:read', 'projects:read tickets:read')",
                           name="ck_mcp_consent_read_scopes"),
        sa.CheckConstraint("status IN ('pending', 'approved', 'denied', 'revoked')",
                           name="ck_mcp_consent_status"),
    )
    for column in ("user_id", "expires_at", "handle_hash"):
        op.create_index("ix_mcp_consents_" + column, "mcp_consents", [column],
                        unique=column == "handle_hash")


def downgrade():
    op.drop_table("mcp_consents")
