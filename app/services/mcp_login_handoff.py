"""Bound anonymous login handoffs; no credentials or user authority in records."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from hashlib import sha256
import json
import re
import secrets

from sqlalchemy import delete, func, select, update

from app.core.time import utc_now
from app.models.mcp_login_handoff import MCPLoginHandoff, MCPLoginHandoffLimit
from app.services.mcp_authorization import MCPAccessDenied
from app.services.mcp_codes import _require_live_session
from app.services.mcp_grants import lock_mcp_grant_subject
from app.services.auth import AuthContext

HANDOFF_LIFETIME = timedelta(minutes=5)
MAX_HANDOFFS = 64
COOKIE_NAME = "__Host-telaryn_mcp_handoff"
_SECRET = re.compile(r"[A-Za-z0-9_-]{64}")


class HandoffCapacity(Exception):
    pass


@dataclass(frozen=True)
class StartedHandoff:
    handle: str = field(repr=False)
    browser_secret: str = field(repr=False)


def _digest(value):
    if not isinstance(value, str) or not _SECRET.fullmatch(value):
        raise MCPAccessDenied("MCP access denied.")
    return sha256(value.encode("ascii")).hexdigest()


def begin_login_handoff(db, *, registration, fields):
    """Store only previously validated fields. Caller commits before response."""
    payload = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    if len(payload) > 4096:
        raise MCPAccessDenied("MCP access denied.")
    # A database singleton serializes all anonymous creation, including
    # separate processes, without relying on IP or browser identity.
    locked = db.execute(update(MCPLoginHandoffLimit).where(
        MCPLoginHandoffLimit.id == 1,
    ).values(id=MCPLoginHandoffLimit.id))
    if locked.rowcount != 1:
        raise HandoffCapacity()
    now = utc_now()
    db.execute(delete(MCPLoginHandoff).where(MCPLoginHandoff.expires_at <= now))
    if db.scalar(select(func.count()).select_from(MCPLoginHandoff)) >= MAX_HANDOFFS:
        raise HandoffCapacity()
    handle, browser_secret = secrets.token_urlsafe(48), secrets.token_urlsafe(48)
    db.add(MCPLoginHandoff(
        handle_hash=_digest(handle), browser_hash=_digest(browser_secret),
        request_json=payload, issuer=registration.binding.issuer,
        issued_at=now, expires_at=now + HANDOFF_LIFETIME,
    ))
    db.flush()
    return StartedHandoff(handle, browser_secret)


def take_login_handoff(db, *, auth, registration, handle, browser_secret):
    """Atomically consume one browser-bound record after a fresh real login.

    The caller revalidates the frozen request, creates consent in this
    transaction, and commits before returning the consent page. No redirect
    target or workspace selection may be supplied by the resume form.
    """
    if not isinstance(auth, AuthContext):
        raise MCPAccessDenied("MCP access denied.")
    handle_hash, browser_hash = _digest(handle), _digest(browser_secret)
    user_id, session_id = auth.user.id, auth.session.id
    if not lock_mcp_grant_subject(db, user_id=user_id):
        raise MCPAccessDenied("MCP access denied.")
    now = utc_now()
    _require_live_session(db, user_id=user_id, session_id=session_id, now=now)
    filters = (
        MCPLoginHandoff.handle_hash == handle_hash,
        MCPLoginHandoff.browser_hash == browser_hash,
        MCPLoginHandoff.issuer == registration.binding.issuer,
        MCPLoginHandoff.issued_at <= now,
        MCPLoginHandoff.expires_at > now,
    )
    row = db.execute(select(MCPLoginHandoff.id, MCPLoginHandoff.request_json,
                            MCPLoginHandoff.issued_at).where(*filters)).one_or_none()
    if row is None or auth.session.created_at < row.issued_at:
        raise MCPAccessDenied("MCP access denied.")
    removed = db.execute(delete(MCPLoginHandoff).where(MCPLoginHandoff.id == row.id, *filters))
    if removed.rowcount != 1:
        raise MCPAccessDenied("MCP access denied.")
    return json.loads(row.request_json)
