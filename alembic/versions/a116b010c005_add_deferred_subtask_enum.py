"""Align PostgreSQL subtask status with the supported deferred workflow.

Revision ID: a116b010c005
Revises: a116b010c004
"""
from alembic import op

revision = "a116b010c005"
down_revision = "a116b010c004"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TYPE subtaskstatus ADD VALUE IF NOT EXISTS 'DEFERRED'")


def downgrade():
    # PostgreSQL cannot remove an enum label without recreating its type.
    # Keep the additive label: older code already supports deferred work.
    pass
