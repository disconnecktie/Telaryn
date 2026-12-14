"""Record allowlisted security outcomes inside authoritative transactions.

No arbitrary payload, free-form description, URL, identity claims,
credential/digest or request headers. Actor and subject IDs come from trusted service state.
Public-client events identify a registered client and credential subject,
not an independently authenticated human or confidential client.
"""
from enum import StrEnum

from sqlalchemy.orm import Session

from app.core.time import utc_now
from app.models.mcp_security_event import MCPSecurityEvent


class SecurityEvent(StrEnum):
    CONSENT_APPROVED = "consent_approved"
    CONSENT_DENIED = "consent_denied"
    CODE_ISSUED = "code_issued"
    GRANT_ISSUED = "grant_issued"
    CODE_REPLAY = "code_replay"
    GRANT_REVOKED = "grant_revoked"
    SUBJECT_INVALIDATED = "subject_invalidated"
    ACCOUNT_DISABLED = "account_disabled"
    ACCOUNT_REACTIVATED = "account_reactivated"
    WORKSPACE_ROLE_CHANGED = "workspace_role_changed"
    WORKSPACE_MEMBERSHIP_REMOVED = "workspace_membership_removed"
    CREDENTIAL_CLEANUP = "credential_cleanup"


class ActorKind(StrEnum):
    BROWSER_USER = "browser_user"
    PUBLIC_CLIENT = "public_client"
    ADMINISTRATOR = "administrator"
    MAINTENANCE = "maintenance"
    INTERNAL = "internal"


def record_mcp_security_event(
    db: Session, *, event: SecurityEvent, actor_kind: ActorKind,
    subject_user_id: int, actor_user_id: int | None = None,
    workspace_id: int | None = None, client_id: str | None = None,
    consent_id: int | None = None, code_id: int | None = None,
    grant_id: int | None = None, affected_count: int = 1,
) -> None:
    """Append and flush; caller owns commit/rollback. Never accept request data."""
    if not isinstance(event, SecurityEvent) or not isinstance(actor_kind, ActorKind):
        raise ValueError("Invalid MCP audit classification.")
    ids = (subject_user_id, actor_user_id, workspace_id, consent_id, code_id, grant_id)
    if (subject_user_id is None
            or any(v is not None and (type(v) is not int or v <= 0) for v in ids)
            or type(affected_count) is not int or affected_count < 0):
        raise ValueError("Invalid MCP audit identifiers.")
    if ((actor_kind in {ActorKind.BROWSER_USER, ActorKind.ADMINISTRATOR})
            != (actor_user_id is not None)):
        raise ValueError("Invalid MCP audit actor.")
    if actor_kind == ActorKind.BROWSER_USER and actor_user_id != subject_user_id:
        raise ValueError("Invalid MCP browser actor.")
    if client_id is not None and (not isinstance(client_id, str) or not 1 <= len(client_id) <= 200
            or not client_id.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in client_id)):
        raise ValueError("Invalid MCP audit client.")
    if actor_kind == ActorKind.PUBLIC_CLIENT and client_id is None:
        raise ValueError("Missing MCP audit client.")
    db.add(MCPSecurityEvent(
        event=event.value, actor_kind=actor_kind.value, actor_user_id=actor_user_id,
        subject_user_id=subject_user_id, workspace_id=workspace_id, client_id=client_id,
        consent_id=consent_id, code_id=code_id, grant_id=grant_id,
        affected_count=affected_count, created_at=utc_now(),
    ))
    db.flush()
