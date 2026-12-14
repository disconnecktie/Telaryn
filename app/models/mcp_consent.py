"""Persist authenticated, single-use MCP consent requests."""
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import UTCDateTime


class MCPConsent(Base):
    __tablename__ = "mcp_consents"
    __table_args__ = (
        CheckConstraint("expires_at > issued_at", name="ck_mcp_consent_lifetime"),
        CheckConstraint(
            "scopes IN ('projects:read', 'tickets:read', 'projects:read tickets:read')",
            name="ck_mcp_consent_read_scopes",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'denied', 'revoked')",
            name="ck_mcp_consent_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("auth_sessions.id", ondelete="CASCADE"))
    issuer: Mapped[str] = mapped_column(String(512))
    client_id: Mapped[str] = mapped_column(String(200))
    resource: Mapped[str] = mapped_column(String(512))
    redirect_uri: Mapped[str] = mapped_column(String(2048))
    scopes: Mapped[str] = mapped_column(String(100))
    oauth_state: Mapped[str] = mapped_column(String(512))
    code_challenge: Mapped[str] = mapped_column(String(43))
    handle_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    csrf_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    issued_at: Mapped[datetime] = mapped_column(UTCDateTime())
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    approved_workspace_id: Mapped[int | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True
    )
