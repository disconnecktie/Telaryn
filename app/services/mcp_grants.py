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

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.time import utc_now
from app.models.mcp_grant import MCPGrant
from app.services.mcp_authorization import (
    MCPAccessDenied, MCPReadPrincipal, require_mcp_read_access,
)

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


def issue_mcp_grant(
    db: Session, *, user_id: int, workspace_id: int,
    scopes: frozenset[str], binding: MCPBinding,
) -> tuple[MCPGrant, str]:
    """Create a read-only grant after verified consent; return raw token once.

    Caller must commit successfully before delivering the token externally.
    """
    if not isinstance(scopes, frozenset) or not scopes:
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
    return grant, raw


def _binding_filters(binding: MCPBinding):
    return (MCPGrant.issuer == binding.issuer,
            MCPGrant.client_id == binding.client_id,
            MCPGrant.resource == binding.resource)


def verify_mcp_grant(
    db: Session, *, token: str, binding: MCPBinding, required_scope: str,
) -> MCPReadPrincipal:
    """Resolve the immutable stored binding and recheck current membership.

    Use a fresh transaction per invocation; no caller-controlled user or
    workspace overrides, and no cached authorization result.
    """
    now = utc_now()
    row = db.execute(
        select(MCPGrant.user_id, MCPGrant.workspace_id, MCPGrant.scopes).where(
            MCPGrant.token_hash == _token_digest(token),
            *_binding_filters(binding),
            MCPGrant.revoked_at.is_(None),
            MCPGrant.issued_at <= now,
            MCPGrant.expires_at > now,
        )
    ).one_or_none()
    if row is None:
        raise MCPAccessDenied("MCP access denied.")
    return require_mcp_read_access(
        db, user_id=row.user_id, workspace_id=row.workspace_id,
        granted_scopes=frozenset(row.scopes.split(" ")), required_scope=required_scope,
    )


def revoke_mcp_grant(db: Session, *, token: str, binding: MCPBinding) -> None:
    """Independently revoke the matching credential; unknown tokens are no-ops.

    No browser session or other MCP grant is changed. Future HTTP handling
    must validate the registered client before invoking this operation.
    """
    try:
        digest = _token_digest(token)
    except MCPAccessDenied:
        return
    db.execute(
        update(MCPGrant).where(
            MCPGrant.token_hash == digest,
            *_binding_filters(binding),
            MCPGrant.revoked_at.is_(None),
        ).values(revoked_at=utc_now())
    )
