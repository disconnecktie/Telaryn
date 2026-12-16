"""Internal authenticated consent transaction, not an HTTP/OAuth adapter.

The future browser adapter must authenticate via the real cookie dependency,
enforce exact Origin on decision POSTs, render escaped data, deliver nonce
only to the authenticated consent page, and commit before redirecting.
Registration must come from trusted configuration, never request parameters.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from hashlib import sha256
from hmac import compare_digest
import re
import secrets

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.time import utc_now
from app.models.mcp_consent import MCPConsent
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.auth import AuthContext
from app.services.mcp_authorization import MCPAccessDenied, READ_SCOPES, ROLE_SCOPES, mcp_pilot_allows
from app.services.mcp_codes import (
    CHALLENGE_PATTERN, MCPCodeRegistration, _match_request, _require_live_session,
    issue_mcp_code,
)
from app.services.mcp_grants import lock_mcp_grant_subject

from app.services.mcp_security_audit import ActorKind, SecurityEvent, record_mcp_security_event

CONSENT_LIFETIME = timedelta(minutes=5)
SECRET_PATTERN = re.compile(r"[A-Za-z0-9_-]{64}")


@dataclass(frozen=True)
class WorkspaceChoice:
    id: int
    name: str


@dataclass(frozen=True)
class ConsentView:
    client_id: str
    resource: str
    scopes: frozenset[str]
    workspaces: tuple[WorkspaceChoice, ...]


@dataclass(frozen=True)
class StartedConsent:
    handle: str = field(repr=False)
    csrf: str = field(repr=False)
    view: ConsentView


@dataclass(frozen=True)
class ConsentResult:
    redirect_uri: str
    state: str = field(repr=False)
    code: str | None = field(default=None, repr=False)
    error: str | None = None


def _deny():
    return MCPAccessDenied("MCP access denied.")


def _digest(raw: str) -> str:
    if not isinstance(raw, str) or not SECRET_PATTERN.fullmatch(raw):
        raise _deny()
    return sha256(raw.encode("ascii")).hexdigest()


def _subject(db, auth):
    if not isinstance(auth, AuthContext):
        raise _deny()
    user_id, session_id = auth.user.id, auth.session.id
    if not lock_mcp_grant_subject(db, user_id=user_id):
        raise _deny()
    now = utc_now()
    _require_live_session(db, user_id=user_id, session_id=session_id, now=now)
    if db.scalar(select(User.account_status).where(User.id == user_id)) != "active":
        raise _deny()
    return user_id, session_id, now


def _choices(db, user_id, scopes):
    rows = db.execute(select(Workspace.id, Workspace.name, WorkspaceMembership.role)
        .join(WorkspaceMembership, WorkspaceMembership.workspace_id == Workspace.id)
        .where(WorkspaceMembership.user_id == user_id)
        .order_by(Workspace.name, Workspace.id))
    return tuple(WorkspaceChoice(row.id, row.name) for row in rows
                 if scopes <= ROLE_SCOPES.get(row.role, frozenset())
                 and mcp_pilot_allows(user_id, row.id))


def _view(db, *, user_id, client_id, resource, scopes):
    return ConsentView(client_id, resource, scopes, _choices(db, user_id, scopes))


def begin_mcp_consent(
    db: Session, *, auth: AuthContext, registration: MCPCodeRegistration,
    client_id: str, resource: str, redirect_uri: str, scopes: frozenset[str],
    state: str, code_challenge: str, code_challenge_method: str,
) -> StartedConsent:
    """Freeze the validated OAuth request after real browser authentication."""
    _match_request(registration, client_id=client_id, resource=resource, redirect_uri=redirect_uri)
    if (not isinstance(scopes, frozenset) or not scopes or not scopes <= READ_SCOPES
            or not isinstance(state, str) or not 1 <= len(state) <= 512
            or not state.isascii() or any(ord(c) < 33 or ord(c) == 127 for c in state)
            or code_challenge_method != "S256"
            or not isinstance(code_challenge, str) or not CHALLENGE_PATTERN.fullmatch(code_challenge)):
        raise _deny()
    user_id, session_id, now = _subject(db, auth)
    view = _view(db, user_id=user_id, client_id=client_id, resource=resource, scopes=scopes)
    if settings.environment != "development" and not view.workspaces:
        raise _deny()
    handle, csrf = secrets.token_urlsafe(48), secrets.token_urlsafe(48)
    db.add(MCPConsent(
        user_id=user_id, session_id=session_id,
        issuer=registration.binding.issuer, client_id=client_id,
        resource=resource, redirect_uri=redirect_uri, scopes=" ".join(sorted(scopes)),
        oauth_state=state, code_challenge=code_challenge,
        handle_hash=_digest(handle), csrf_hash=_digest(csrf), status="pending",
        issued_at=now, expires_at=now + CONSENT_LIFETIME,
    ))
    db.flush()
    return StartedConsent(handle, csrf, view)


def _pending(db, auth, registration, handle):
    user_id, session_id, now = _subject(db, auth)
    binding = registration.binding
    row = db.scalar(select(MCPConsent).where(
        MCPConsent.handle_hash == _digest(handle),
        MCPConsent.user_id == user_id, MCPConsent.session_id == session_id,
        MCPConsent.issuer == binding.issuer, MCPConsent.client_id == binding.client_id,
        MCPConsent.resource == binding.resource,
        MCPConsent.redirect_uri == registration.redirect_uri,
        MCPConsent.status == "pending", MCPConsent.issued_at <= now,
        MCPConsent.expires_at > now,
    ).execution_options(populate_existing=True))
    if row is None:
        raise _deny()
    return row, now


def read_mcp_consent(
    db: Session, *, auth: AuthContext, registration: MCPCodeRegistration, handle: str,
) -> ConsentView:
    """Recompute eligible workspace choices without exposing state or secrets."""
    row, _ = _pending(db, auth, registration, handle)
    return _view(db, user_id=row.user_id, client_id=row.client_id,
                 resource=row.resource, scopes=frozenset(row.scopes.split(" ")))


def decide_mcp_consent(
    db: Session, *, auth: AuthContext, registration: MCPCodeRegistration,
    handle: str, csrf: str, decision: str, workspace_id: int | None = None,
) -> ConsentResult:
    """Approve one explicit workspace or deny. No request parameter overrides.

    The frozen request, decision and code issuance share one transaction.
    On failure the caller must roll back. Do not deliver the result until commit.
    """
    row, now = _pending(db, auth, registration, handle)
    if not compare_digest(row.csrf_hash, _digest(csrf)):
        raise _deny()
    scopes = frozenset(row.scopes.split(" "))
    if decision == "approve":
        if (type(workspace_id) is not int
                or workspace_id not in {w.id for w in _choices(db, row.user_id, scopes)}):
            raise _deny()
        status = "approved"
    elif decision == "deny" and workspace_id is None:
        status = "denied"
    else:
        raise _deny()
    changed = db.execute(update(MCPConsent).where(
        MCPConsent.id == row.id, MCPConsent.status == "pending",
        MCPConsent.expires_at > now,
    ).values(status=status, decided_at=now, approved_workspace_id=workspace_id))
    if changed.rowcount != 1:
        raise _deny()
    record_mcp_security_event(
        db, event=SecurityEvent.CONSENT_APPROVED if status == "approved" else SecurityEvent.CONSENT_DENIED,
        actor_kind=ActorKind.BROWSER_USER, actor_user_id=row.user_id,
        subject_user_id=row.user_id, workspace_id=workspace_id,
        client_id=row.client_id, consent_id=row.id,
    )
    if status == "denied":
        return ConsentResult(row.redirect_uri, row.oauth_state, error="access_denied")
    code = issue_mcp_code(
        db, auth=auth, workspace_id=workspace_id, scopes=scopes,
        registration=registration, client_id=row.client_id, resource=row.resource,
        redirect_uri=row.redirect_uri, code_challenge=row.code_challenge,
        code_challenge_method="S256",
    )
    return ConsentResult(row.redirect_uri, row.oauth_state, code=code)
