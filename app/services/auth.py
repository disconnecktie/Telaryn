"""Own password hashing, opaque sessions, and authenticated workspace resolution."""

from __future__ import annotations

from base64 import urlsafe_b64encode
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import secrets
import re

from fastapi import Cookie, Depends, HTTPException, status
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.time import utc_now
from app.db.session import get_db
from app.models.auth_session import AuthSession
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership


password_hash = PasswordHash.recommended()
MCP_BROWSER_PREFIX = "mcp_browser_"
MCP_BROWSER_PATTERN = re.compile(r"mcp_browser_[A-Za-z0-9_-]{64}")


def utcnow() -> datetime:
    """Return aware UTC for compatibility with existing authentication callers."""
    return utc_now()


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, encoded: str | None) -> bool:
    return bool(encoded) and password_hash.verify(password, encoded)


def digest_session_token(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def digest_mcp_browser_token(token: str) -> str:
    # Full 256-bit digest, encoded in a non-hex namespace. Ordinary session
    # lookups (including older backend images) can never match these rows.
    return "mcp:" + urlsafe_b64encode(sha256(token.encode("utf-8")).digest()).decode("ascii").rstrip("=")


@dataclass(frozen=True)
class AuthContext:
    user: User
    workspace: Workspace
    session: AuthSession


def create_auth_session(db: Session, user: User, *, workspace_id: int | None = None,
                        mcp_browser: bool = False) -> tuple[AuthSession, str]:
    raw_token = secrets.token_urlsafe(48)
    if mcp_browser:
        raw_token = MCP_BROWSER_PREFIX + raw_token
    session = AuthSession(
        user_id=user.id,
        workspace_id=workspace_id,
        token_hash=(digest_mcp_browser_token(raw_token) if mcp_browser
                    else digest_session_token(raw_token)),
        expires_at=utc_now() + (timedelta(minutes=10) if mcp_browser
                                else timedelta(days=settings.session_lifetime_days)),
    )
    db.add(session)
    db.flush()
    return session, raw_token


def authenticate_user(db: Session, email: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    return user if user and user.account_status == "active" and verify_password(password, user.password_hash) else None


def require_auth_context(
    session_token: str | None = Cookie(default=None, alias=settings.session_cookie_name),
    db: Session = Depends(get_db),
) -> AuthContext:
    return _resolve_auth_context(session_token, db, mcp_browser=False)


def require_mcp_browser_context(*, session_token: str | None, db: Session) -> AuthContext:
    """Accept only short-lived MCP consent browser credentials."""
    return _resolve_auth_context(session_token, db, mcp_browser=True)


def _resolve_auth_context(session_token, db, *, mcp_browser):
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required.",
    )
    if (not isinstance(session_token, str) or not session_token
            or (mcp_browser and not MCP_BROWSER_PATTERN.fullmatch(session_token))
            or (not mcp_browser and session_token.startswith(MCP_BROWSER_PREFIX))):
        raise unauthorized
    session = db.scalar(
        select(AuthSession).where(
            AuthSession.token_hash == (digest_mcp_browser_token(session_token) if mcp_browser
                                       else digest_session_token(session_token)),
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > utc_now(),
        )
    )
    if session is None or session.user.account_status != "active":
        raise unauthorized
    membership_query = select(WorkspaceMembership).where(WorkspaceMembership.user_id == session.user_id)
    if mcp_browser and session.workspace_id is None:
        raise unauthorized
    if session.workspace_id is not None:
        membership_query = membership_query.where(WorkspaceMembership.workspace_id == session.workspace_id)
    membership = db.scalar(membership_query.order_by(WorkspaceMembership.id))
    if membership is None:
        raise unauthorized
    return AuthContext(user=session.user, workspace=membership.workspace, session=session)
