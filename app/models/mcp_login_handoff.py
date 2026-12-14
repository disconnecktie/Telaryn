"""Short-lived anonymous OAuth requests, bound to the initiating browser."""
from datetime import datetime

from sqlalchemy import CheckConstraint, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import UTCDateTime


class MCPLoginHandoffLimit(Base):
    __tablename__ = "mcp_login_handoff_limit"
    __table_args__ = (CheckConstraint("id = 1", name="ck_mcp_login_handoff_singleton"),)

    id: Mapped[int] = mapped_column(primary_key=True)


class MCPLoginHandoff(Base):
    __tablename__ = "mcp_login_handoffs"
    __table_args__ = (CheckConstraint("expires_at > issued_at", name="ck_mcp_login_handoff_lifetime"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    handle_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    browser_hash: Mapped[str] = mapped_column(String(64))
    request_json: Mapped[str] = mapped_column(Text)
    issuer: Mapped[str] = mapped_column(String(512))
    issued_at: Mapped[datetime] = mapped_column(UTCDateTime())
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True)
