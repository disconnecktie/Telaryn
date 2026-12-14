"""Bind a redeemed authorization code to precisely its issued grant."""
from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class MCPCodeGrant(Base):
    __tablename__ = "mcp_code_grants"

    code_id: Mapped[int] = mapped_column(
        ForeignKey("mcp_authorization_codes.id", ondelete="CASCADE"), primary_key=True
    )
    grant_id: Mapped[int] = mapped_column(
        ForeignKey("mcp_grants.id", ondelete="CASCADE"), unique=True
    )
