"""Add metadata-only MCP read-tool attribution.

Revision ID: c66e137c9a27
Revises: b55e137c9a26
"""
from alembic import op
import sqlalchemy as sa

revision = "c66e137c9a27"
down_revision = "b55e137c9a26"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("mcp_security_events", sa.Column("tool_name", sa.String(64), nullable=True))
    op.add_column("mcp_security_events", sa.Column("tool_outcome", sa.String(32), nullable=True))


def downgrade():
    # A downgrade removes tool classification, not the event or its attribution.
    # Preserve/export audit history before an operational rollback.
    op.drop_column("mcp_security_events", "tool_outcome")
    op.drop_column("mcp_security_events", "tool_name")
