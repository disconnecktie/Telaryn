"""Internal post-consent authorization-code persistence and S256 exchange.

Not an OAuth HTTP server. Only a future reviewed adapter may invoke issuance
after authenticating the browser and verifying an explicit, single-use,
server-bound consent transaction. Never trust client-supplied identity,
session IDs, registration configuration or claims of consent. The caller
owns commit/rollback and must not deliver credentials before commit.
"""
from __future__ import annotations

from base64 import urlsafe_b64encode
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from hmac import compare_digest
import re
import secrets
from urllib.parse import urlsplit

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.time import utc_now
from app.models.auth_session import AuthSession
from app.models.mcp_authorization_code import MCPAuthorizationCode as Code
from app.models.mcp_code_grant import MCPCodeGrant
from app.models.mcp_grant import MCPGrant
from app.models.workspace_membership import WorkspaceMembership
from app.services.auth import AuthContext
from app.services.mcp_authorization import MCPAccessDenied, READ_SCOPES, require_mcp_read_access
from app.services.mcp_grants import MCPBinding, issue_mcp_grant, lock_mcp_grant_subject

from app.services.mcp_security_audit import ActorKind, SecurityEvent, record_mcp_security_event

CODE_LIFETIME = timedelta(minutes=2)
CODE_PATTERN = re.compile(r"mcc_[A-Za-z0-9_-]{64}")
CHALLENGE_PATTERN = re.compile(r"[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]")
VERIFIER_PATTERN = re.compile(r"[A-Za-z0-9._~-]{43,128}")


class MCPCodeReplay(MCPAccessDenied):
    """Verified replay: caller MUST commit exact-grant revocation before denial."""


def _deny():
    return MCPAccessDenied("MCP access denied.")


@dataclass(frozen=True)
class MCPCodeRegistration:
    """Server-owned registration for one public PKCE client and exact callback."""

    binding: MCPBinding
    redirect_uri: str

    def __post_init__(self):
        if not isinstance(self.binding, MCPBinding):
            raise ValueError("Invalid MCP registration.")
        for value in (self.binding.issuer, self.binding.resource, self.redirect_uri):
            if (not isinstance(value, str) or not 1 <= len(value) <= 2048
                    or not value.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in value)
                    or any(c in value for c in ("#", "\\", "*"))):
                raise ValueError("Invalid MCP registration.")
            uri = urlsplit(value)
            if uri.scheme != "https" or not uri.hostname or uri.username is not None or uri.password is not None:
                raise ValueError("Invalid MCP registration.")
            _ = uri.port
        if urlsplit(self.binding.issuer).query or urlsplit(self.binding.resource).query:
            raise ValueError("Invalid MCP registration.")


def _digest(raw: str) -> str:
    if not isinstance(raw, str) or not CODE_PATTERN.fullmatch(raw):
        raise _deny()
    return sha256(raw.encode("ascii")).hexdigest()


def _match_request(registration, *, client_id, resource, redirect_uri):
    if (client_id != registration.binding.client_id
            or resource != registration.binding.resource
            or redirect_uri != registration.redirect_uri):
        raise _deny()


def _require_live_session(db, *, user_id, session_id, now):
    # No default/first-workspace fallback: the browser session must still
    # belong to an existing membership in its original explicit workspace.
    live = db.scalar(select(AuthSession.id).join(
        WorkspaceMembership,
        (WorkspaceMembership.user_id == AuthSession.user_id)
        & (WorkspaceMembership.workspace_id == AuthSession.workspace_id),
    ).where(
        AuthSession.id == session_id, AuthSession.user_id == user_id,
        AuthSession.revoked_at.is_(None), AuthSession.expires_at > now,
    ).with_for_update(of=AuthSession))
    if live is None:
        raise _deny()


def issue_mcp_code(
    db: Session, *, auth: AuthContext, workspace_id: int, scopes: frozenset[str],
    registration: MCPCodeRegistration, client_id: str, resource: str,
    redirect_uri: str, code_challenge: str, code_challenge_method: str,
) -> str:
    """Persist a code AFTER trusted approval; this is not a consent verifier."""
    _match_request(registration, client_id=client_id, resource=resource, redirect_uri=redirect_uri)
    if (not isinstance(auth, AuthContext)
            or not isinstance(scopes, frozenset) or not scopes or not scopes <= READ_SCOPES
            or code_challenge_method != "S256"
            or not isinstance(code_challenge, str) or not CHALLENGE_PATTERN.fullmatch(code_challenge)):
        raise _deny()
    user_id, session_id = auth.user.id, auth.session.id
    if not lock_mcp_grant_subject(db, user_id=user_id):
        raise _deny()
    now = utc_now()
    _require_live_session(db, user_id=user_id, session_id=session_id, now=now)
    require_mcp_read_access(db, user_id=user_id, workspace_id=workspace_id,
                            granted_scopes=scopes, required_scope=next(iter(scopes)))
    raw = "mcc_" + secrets.token_urlsafe(48)
    code_row = Code(user_id=user_id, workspace_id=workspace_id, session_id=session_id,
                issuer=registration.binding.issuer, client_id=client_id, resource=resource,
                redirect_uri=redirect_uri, scopes=" ".join(sorted(scopes)),
                code_hash=_digest(raw), code_challenge=code_challenge,
                issued_at=now, expires_at=now + CODE_LIFETIME)
    db.add(code_row)
    db.flush()
    record_mcp_security_event(
        db, event=SecurityEvent.CODE_ISSUED, actor_kind=ActorKind.BROWSER_USER,
        actor_user_id=user_id, subject_user_id=user_id, workspace_id=workspace_id,
        client_id=client_id, code_id=code_row.id,
    )
    return raw


def exchange_mcp_code(
    db: Session, *, code: str, registration: MCPCodeRegistration,
    client_id: str, resource: str, redirect_uri: str, code_verifier: str,
):
    """Atomically consume a valid code and issue its bound grant.

    No requested workspace or scope overrides. Roll back the entire
    transaction on ordinary errors, and return the raw token only after commit.
    MCPCodeReplay is special: commit its revocation in the dedicated request
    transaction, then return the same invalid_grant error as other denials.
    """
    _match_request(registration, client_id=client_id, resource=resource, redirect_uri=redirect_uri)
    digest = _digest(code)
    if not isinstance(code_verifier, str) or not VERIFIER_PATTERN.fullmatch(code_verifier):
        raise _deny()
    challenge = urlsafe_b64encode(sha256(code_verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    binding = registration.binding
    filters = (
        Code.code_hash == digest, Code.issuer == binding.issuer,
        Code.client_id == client_id, Code.resource == resource,
        Code.redirect_uri == redirect_uri,
    )
    subject = db.scalar(select(Code.user_id).where(*filters))
    if subject is None or not lock_mcp_grant_subject(db, user_id=subject):
        raise _deny()
    now = utc_now()
    row = db.execute(select(Code.id, Code.user_id, Code.workspace_id, Code.session_id,
                            Code.scopes, Code.code_challenge, Code.consumed_at,
                            Code.revoked_at, Code.issued_at, Code.expires_at)
                     .where(*filters)).one_or_none()
    if row is None or not compare_digest(row.code_challenge, challenge):
        raise _deny()
    # Correct client/binding AND PKCE proof are required before replay
    # can invalidate anything. Retain consumed codes beyond their original
    # expiry while a linked grant may still be usable.
    if row.consumed_at is not None:
        linked = select(MCPCodeGrant.grant_id).where(MCPCodeGrant.code_id == row.id)
        grant_id = db.scalar(select(MCPGrant.id).where(
            MCPGrant.id.in_(linked), MCPGrant.user_id == row.user_id,
            MCPGrant.workspace_id == row.workspace_id, MCPGrant.issuer == binding.issuer,
            MCPGrant.client_id == client_id, MCPGrant.resource == resource,
        ))
        changed = db.execute(update(MCPGrant).where(
            MCPGrant.id.in_(linked),
            MCPGrant.user_id == row.user_id, MCPGrant.workspace_id == row.workspace_id,
            MCPGrant.issuer == binding.issuer, MCPGrant.client_id == client_id,
            MCPGrant.resource == resource, MCPGrant.revoked_at.is_(None),
        ).values(revoked_at=now))
        record_mcp_security_event(
            db, event=SecurityEvent.CODE_REPLAY, actor_kind=ActorKind.PUBLIC_CLIENT,
            subject_user_id=row.user_id, workspace_id=row.workspace_id, client_id=client_id,
            code_id=row.id, grant_id=grant_id, affected_count=changed.rowcount or 0,
        )
        raise MCPCodeReplay("MCP access denied.")
    if row.revoked_at is not None or not row.issued_at <= now < row.expires_at:
        raise _deny()
    live_filters = (*filters, Code.consumed_at.is_(None), Code.revoked_at.is_(None),
                    Code.issued_at <= now, Code.expires_at > now)
    _require_live_session(db, user_id=row.user_id, session_id=row.session_id, now=now)
    scopes = frozenset(row.scopes.split(" "))
    require_mcp_read_access(db, user_id=row.user_id, workspace_id=row.workspace_id,
                            granted_scopes=scopes, required_scope=next(iter(scopes)))
    consumed = db.execute(update(Code).where(Code.id == row.id, *live_filters).values(consumed_at=now))
    if consumed.rowcount != 1:
        raise _deny()
    grant, token = issue_mcp_grant(db, user_id=row.user_id, workspace_id=row.workspace_id,
                                   scopes=scopes, binding=binding, code_id=row.id)
    db.add(MCPCodeGrant(code_id=row.id, grant_id=grant.id))
    db.flush()
    return grant, token
