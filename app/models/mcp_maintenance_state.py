"""Singleton database coordination state for bounded MCP maintenance."""
from datetime import datetime

from sqlalchemy import CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import UTCDateTime


class MCPMaintenanceState(Base):
    __tablename__ = "mcp_maintenance_state"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_mcp_maintenance_singleton"),
        CheckConstraint("last_user_id >= 0", name="ck_mcp_maintenance_cursor"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    next_due_at: Mapped[datetime] = mapped_column(UTCDateTime())
    last_user_id: Mapped[int] = mapped_column(default=0)
