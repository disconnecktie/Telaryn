"""Link redeemed MCP codes to grants for exact replay revocation.

Revision ID: e50e137c9a23
Revises: d47e137c9a22
"""
from alembic import op
import sqlalchemy as sa

from app.core.time import utc_now
from app.db.types import UTCDateTime

revision = "e50e137c9a23"
down_revision = "d47e137c9a22"
branch_labels = None
depends_on = None


def _invalidate_unlinked_credentials():
    # Do not guess which historical code produced a grant. Reauthorization
    # is safer; a rollback must not leave live grants without replay linkage.
    now = utc_now()
    for name in ("mcp_grants", "mcp_authorization_codes"):
        table = sa.table(name, sa.column("revoked_at", UTCDateTime()))
        op.execute(table.update().where(table.c.revoked_at.is_(None)).values(revoked_at=now))


def upgrade():
    op.create_table(
        "mcp_code_grants",
        sa.Column("code_id", sa.Integer(),
                  sa.ForeignKey("mcp_authorization_codes.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("grant_id", sa.Integer(),
                  sa.ForeignKey("mcp_grants.id", ondelete="CASCADE"), nullable=False, unique=True),
    )
    _invalidate_unlinked_credentials()


def downgrade():
    _invalidate_unlinked_credentials()
    op.drop_table("mcp_code_grants")
