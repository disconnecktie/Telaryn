"""Preserve imported historical attribution without linking source users.

Revision ID: a116b010c004
Revises: a109b010c003
"""
from alembic import op
import sqlalchemy as sa

revision = "a116b010c004"
down_revision = "a109b010c003"
branch_labels = None
depends_on = None

AUTHOR_TABLES = (
    "ticket_update_entries", "ticket_status_events",
    "project_lifecycle_events", "project_ai_policy_events",
)
PROJECT_ACTORS = (
    ("project_lifecycle_events", "actor_user_id"),
    ("project_ai_policy_events", "actor_id"),
)


def upgrade():
    for table in (*AUTHOR_TABLES, "ticket_activity_events"):
        op.add_column(table, sa.Column("imported", sa.Boolean(), nullable=False, server_default=sa.false()))
    for table in AUTHOR_TABLES:
        op.add_column(table, sa.Column("imported_author", sa.Text(), nullable=True))
    op.add_column("ticket_activity_events", sa.Column("source_actor_type", sa.String(30), nullable=True))
    for table, actor in PROJECT_ACTORS:
        with op.batch_alter_table(table) as batch:
            batch.alter_column(actor, existing_type=sa.Integer(), nullable=True)


def downgrade():
    # Never silently destroy attribution or misrepresent historical records.
    connection = op.get_bind()
    for table in (*AUTHOR_TABLES, "ticket_activity_events"):
        if connection.execute(sa.text(f"SELECT COUNT(*) FROM {table} WHERE imported = true")).scalar():
            raise RuntimeError("Downgrade would lose imported history provenance.")
    for table, actor in PROJECT_ACTORS:
        with op.batch_alter_table(table) as batch:
            batch.alter_column(actor, existing_type=sa.Integer(), nullable=False)
    op.drop_column("ticket_activity_events", "source_actor_type")
    for table in AUTHOR_TABLES:
        op.drop_column(table, "imported_author")
    for table in (*AUTHOR_TABLES, "ticket_activity_events"):
        op.drop_column(table, "imported")
