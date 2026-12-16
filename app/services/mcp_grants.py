"""Internal MCP grant persistence and validation; no OAuth routes or refresh.

Issuance must only be invoked after a future trusted server-side OAuth
consent and code-exchange flow. Never take identity, scopes or binding
configuration directly from tool arguments. The caller owns the transaction.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
import re
import secrets

from sqlalchemy import exists, false, select, update
from sqlalchemy.orm import Session

from app.core.time import utc_now
from app.models.mcp_grant import MCPGrant
from app.models.mcp_authorization_code import MCPAuthorizationCode as Code
from app.models.mcp_consent import MCPConsent
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.mcp_authorization import (
    MCPAccessDenied, MCPReadPrincipal, mcp_pilot_allows, require_mcp_read_access,
)

from app.services.mcp_security_audit import ActorKind, SecurityEvent, record_mcp_security_event

ACCESS_LIFETIME = timedelta(minutes=15)
TOKEN_PATTERN = re.compile(r"mcp_[A-Za-z0-9_-]{64}")


@dataclass(frozen=True)
class MCPBinding:
    """Trusted server configuration, not a client-supplied resource selector."""

    issuer: str
    client_id: str
    resource: str

    def __post_init__(self):
        for value, limit in ((self.issuer, 512), (self.client_id, 200), (self.resource, 512)):
            if (not isinstance(value, str) or not 1 <= len(value) <= limit
                    or not value.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in value)):
                raise ValueError("Invalid MCP binding.")


def _token_digest(token: str) -> str:
    if not isinstance(token, str) or not TOKEN_PATTERN.fullmatch(token):
        raise MCPAccessDenied("MCP access denied.")
    return sha256(token.encode("ascii")).hexdigest()


def lock_mcp_grant_subject(db: Session, *, user_id: int) -> bool:
    """Serialize issuance with supported account/membership lifecycle writes.

    An unchanged UPDATE takes the user-row write lock in PostgreSQL and
    the writer lock in SQLite. Keep the lock through the caller's commit
    or rollback. Preserve the existing account update timestamp.
    """
    if type(user_id) is not int or user_id <= 0:
        return False
    result = db.execute(
        update(User).where(User.id == user_id)
        .values(updated_at=User.updated_at)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


def revoke_mcp_grants_for_subject(
    db: Session, *, user_id: int, workspace_id: int | None = None,
    administrator_id: int | None = None,
    lifecycle_event: SecurityEvent = SecurityEvent.SUBJECT_INVALIDATED,
) -> int:
    """Invalidate existing grants inside the authoritative lifecycle transaction.

    The caller must hold the subject lock before the lifecycle change.
    Omitting workspace_id deliberately revokes all grants for this user;
    providing it limits revocation to that exact workspace. No commit here.
    """
    if (type(user_id) is not int or user_id <= 0
            or (workspace_id is not None
                and (type(workspace_id) is not int or workspace_id <= 0))):
        raise ValueError("Invalid MCP revocation subject.")
    filters = [MCPGrant.user_id == user_id, MCPGrant.revoked_at.is_(None)]
    if workspace_id is not None:
        filters.append(MCPGrant.workspace_id == workspace_id)
    result = db.execute(
        update(MCPGrant).where(*filters).values(revoked_at=utc_now())
    )
    # Invalidate pending approvals too; restoration cannot revive old codes.
    code_filters = [Code.user_id == user_id, Code.revoked_at.is_(None),
                    Code.consumed_at.is_(None)]
    if workspace_id is not None:
        code_filters.append(Code.workspace_id == workspace_id)
    codes = db.execute(update(Code).where(*code_filters).values(revoked_at=utc_now()))
    # Workspace selection is not yet bound on pending consent. Any subject
    # authorization change invalidates all of that user's pending requests.
    consents = db.execute(update(MCPConsent).where(
        MCPConsent.user_id == user_id, MCPConsent.status == "pending",
    ).values(status="revoked", decided_at=utc_now()))
    record_mcp_security_event(
        db, event=lifecycle_event,
        actor_kind=ActorKind.ADMINISTRATOR if administrator_id is not None else ActorKind.INTERNAL,
        actor_user_id=administrator_id, subject_user_id=user_id, workspace_id=workspace_id,
        affected_count=(result.rowcount or 0) + (codes.rowcount or 0) + (consents.rowcount or 0),
    )
    return result.rowcount or 0


def issue_mcp_grant(
    db: Session, *, user_id: int, workspace_id: int,
    scopes: frozenset[str], binding: MCPBinding, code_id: int | None = None,
) -> tuple[MCPGrant, str]:
    """Create a read-only grant after verified consent; return raw token once.

    Caller must commit successfully before delivering the token externally.
    """
    if not isinstance(scopes, frozenset) or not scopes:
        raise MCPAccessDenied("MCP access denied.")
    if not lock_mcp_grant_subject(db, user_id=user_id):
        raise MCPAccessDenied("MCP access denied.")
    require_mcp_read_access(
        db, user_id=user_id, workspace_id=workspace_id,
        granted_scopes=scopes, required_scope=next(iter(scopes)),
    )
    raw = "mcp_" + secrets.token_urlsafe(48)
    now = utc_now()
    grant = MCPGrant(
        user_id=user_id, workspace_id=workspace_id,
        issuer=binding.issuer, client_id=binding.client_id, resource=binding.resource,
        scopes=" ".join(sorted(scopes)), token_hash=_token_digest(raw),
        issued_at=now, expires_at=now + ACCESS_LIFETIME,
    )
    db.add(grant)
    db.flush()
    record_mcp_security_event(
        db, event=SecurityEvent.GRANT_ISSUED,
        actor_kind=ActorKind.PUBLIC_CLIENT if code_id is not None else ActorKind.INTERNAL,
        subject_user_id=user_id, workspace_id=workspace_id, client_id=binding.client_id,
        code_id=code_id, grant_id=grant.id,
    )
    return grant, raw


def _binding_filters(binding: MCPBinding):
    return (MCPGrant.issuer == binding.issuer,
            MCPGrant.client_id == binding.client_id,
            MCPGrant.resource == binding.resource)


def live_mcp_grant_filters(*, token: str, binding: MCPBinding, now):
    """Shared exact credential predicates for verification and guarded reads."""
    return (
        MCPGrant.token_hash == _token_digest(token),
        *_binding_filters(binding),
        MCPGrant.revoked_at.is_(None),
        MCPGrant.issued_at <= now,
        MCPGrant.expires_at > now,
    )


def live_mcp_read_predicate(*, token: str, binding: MCPBinding, principal: MCPReadPrincipal):
    """Recheck the verified credential and membership in the scalar data query.

    Use only a principal freshly returned by verify_mcp_grant. This is an
    additional statement-time guard, not a substitute for verification.
    """
    if not mcp_pilot_allows(principal.user_id, principal.workspace_id):
        return false()
    return exists(select(MCPGrant.id).join(
        User, User.id == MCPGrant.user_id,
    ).join(WorkspaceMembership,
        (WorkspaceMembership.user_id == MCPGrant.user_id)
        & (WorkspaceMembership.workspace_id == MCPGrant.workspace_id),
    ).join(Workspace, Workspace.id == MCPGrant.workspace_id).where(
        *live_mcp_grant_filters(token=token, binding=binding, now=utc_now()),
        MCPGrant.user_id == principal.user_id,
        MCPGrant.workspace_id == principal.workspace_id,
        MCPGrant.scopes == " ".join(sorted(principal.scopes)),
        WorkspaceMembership.role == principal.role,
        User.account_status == "active",
    ))


def verify_mcp_grant(
    db: Session, *, token: str, binding: MCPBinding, required_scope: str,
) -> MCPReadPrincipal:
    """Resolve the immutable stored binding and recheck current membership.

    Use a fresh transaction per invocation; no caller-controlled user or
    workspace overrides, and no cached authorization result.
    """
    return _verify_mcp_grant(db, token=token, binding=binding, required_scope=required_scope)


def verify_mcp_transport_grant(db: Session, *, token: str, binding: MCPBinding) -> MCPReadPrincipal:
    """Authenticate discovery/transport, not an individual tool permission.

    Pick a scope from the stored grant, never from a request. Every future
    tool must independently verify its own explicit required scope.
    """
    return _verify_mcp_grant(db, token=token, binding=binding, required_scope=None,
                             transport=True)


def verify_mcp_transport_attribution(db: Session, *, token: str, binding: MCPBinding):
    """Return the verified principal and internal grant ID from the same lookup.

    Attribution survives later revocation/cleanup; it never authorizes a tool.
    """
    return _verify_mcp_grant(db, token=token, binding=binding, required_scope=None,
                             transport=True, attribution=True)


def _verify_mcp_grant(db, *, token, binding, required_scope, transport=False, attribution=False):
    now = utc_now()
    row = db.execute(
        select(MCPGrant.user_id, MCPGrant.workspace_id, MCPGrant.scopes, MCPGrant.id.label("grant_id")).where(
            *live_mcp_grant_filters(token=token, binding=binding, now=now),
        )
    ).one_or_none()
    if row is None:
        raise MCPAccessDenied("MCP access denied.")
    scopes = frozenset(row.scopes.split(" "))
    if transport:
        required_scope = min(scopes) if scopes else None
    principal = require_mcp_read_access(
        db, user_id=row.user_id, workspace_id=row.workspace_id,
        granted_scopes=scopes, required_scope=required_scope,
    )
    return (principal, row.grant_id) if attribution else principal


def revoke_mcp_grant(db: Session, *, token: str, binding: MCPBinding) -> None:
    """Independently revoke the matching credential; unknown tokens are no-ops.

    No browser session or other MCP grant is changed. Future HTTP handling
    must validate the registered client before invoking this operation.
    """
    try:
        digest = _token_digest(token)
    except MCPAccessDenied:
        return
    filters = (MCPGrant.token_hash == digest, *_binding_filters(binding))
    subject = db.scalar(select(MCPGrant.user_id).where(*filters))
    if subject is None or not lock_mcp_grant_subject(db, user_id=subject):
        return
    # Serialize independent revocation with retention and replay mutations.
    row = db.execute(select(MCPGrant.id, MCPGrant.workspace_id).where(
        *filters, MCPGrant.user_id == subject, MCPGrant.revoked_at.is_(None),
    )).one_or_none()
    if row is None:
        return
    changed = db.execute(
        update(MCPGrant).where(
            *filters, MCPGrant.id == row.id, MCPGrant.user_id == subject,
            MCPGrant.revoked_at.is_(None),
        ).values(revoked_at=utc_now())
    )
    if changed.rowcount == 1:
        record_mcp_security_event(
            db, event=SecurityEvent.GRANT_REVOKED, actor_kind=ActorKind.PUBLIC_CLIENT,
            subject_user_id=subject, workspace_id=row.workspace_id,
            client_id=binding.client_id, grant_id=row.id,
        )
