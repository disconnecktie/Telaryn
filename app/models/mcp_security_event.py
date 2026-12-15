"""Durable metadata-only MCP security outcomes, independent of credentials."""
from datetime import datetime

from sqlalchemy import CheckConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import UTCDateTime


class MCPSecurityEvent(Base):
    __tablename__ = "mcp_security_events"
    __table_args__ = (
        CheckConstraint("actor_kind IN ('browser_user', 'public_client', 'administrator', 'maintenance', 'internal')",
                        name="ck_mcp_security_actor_kind"),
        CheckConstraint("affected_count >= 0", name="ck_mcp_security_count"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event: Mapped[str] = mapped_column(String(48), index=True)
    actor_kind: Mapped[str] = mapped_column(String(24))
    actor_user_id: Mapped[int | None] = mapped_column(nullable=True)
    subject_user_id: Mapped[int] = mapped_column(index=True)
    workspace_id: Mapped[int | None] = mapped_column(nullable=True)
    client_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    consent_id: Mapped[int | None] = mapped_column(nullable=True)
    code_id: Mapped[int | None] = mapped_column(nullable=True)
    grant_id: Mapped[int | None] = mapped_column(nullable=True)
    # Only tool-call events populate these closed classification fields.
    tool_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tool_outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    affected_count: Mapped[int] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
