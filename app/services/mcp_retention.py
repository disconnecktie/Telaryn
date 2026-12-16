"""Bounded internal maintenance for expired MCP authentication artifacts.

Not a public endpoint; invoked by the trusted maintenance worker.
Only a trusted maintenance
caller may invoke it, using a dedicated bounded transaction per subject. No
user-facing deletion or browser session cleanup. Audit expiration is a
separate, explicitly enabled maintenance operation.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, exists, or_, select
from sqlalchemy.orm import Session

from app.core.time import utc_now
from app.models.mcp_authorization_code import MCPAuthorizationCode as Code
from app.models.mcp_code_grant import MCPCodeGrant
from app.models.mcp_consent import MCPConsent
from app.models.mcp_grant import MCPGrant
from app.models.mcp_security_event import MCPSecurityEvent
from app.services.mcp_grants import lock_mcp_grant_subject

from app.services.mcp_security_audit import ActorKind, SecurityEvent, record_mcp_security_event

# Conservative credential policy; audit expiration is independently gated.
RETENTION_GRACE = timedelta(hours=24)
MAX_BATCH_SIZE = 100


@dataclass(frozen=True)
class MCPCleanupResult:
    consents: int = 0
    codes: int = 0
    grants: int = 0
    links: int = 0


def cleanup_mcp_credentials(
    db: Session, *, user_id: int, batch_size: int = MAX_BATCH_SIZE,
) -> MCPCleanupResult:
    """Remove expired artifacts for one trusted subject; caller commits/rolls back.

    At most batch_size rows per artifact type, plus one link per removed
    grant. Keep recent revocation/decision timestamps and all code links
    whose grants are retained. Lock the same subject as issuance, replay,
    consent, and lifecycle changes. No configurable clock or retention
    override can be supplied by a request. Use a fresh dedicated session.
    """
    if (type(user_id) is not int or user_id <= 0
            or type(batch_size) is not int or not 1 <= batch_size <= MAX_BATCH_SIZE):
        raise ValueError("Invalid MCP cleanup parameters.")
    if not lock_mcp_grant_subject(db, user_id=user_id):
        return MCPCleanupResult()
    cutoff = utc_now() - RETENTION_GRACE

    # Delete the link explicitly before its grant: SQLite may not enforce
    # foreign-key cascades. Never remove a link owned by another subject,
    # even if inconsistent legacy/direct SQL data is encountered.
    foreign_link = exists(select(MCPCodeGrant.code_id).join(
        Code, Code.id == MCPCodeGrant.code_id,
    ).where(MCPCodeGrant.grant_id == MCPGrant.id, Code.user_id != user_id))
    grants = list(db.scalars(select(MCPGrant.id).where(
        MCPGrant.user_id == user_id, MCPGrant.expires_at <= cutoff,
        or_(MCPGrant.revoked_at.is_(None), MCPGrant.revoked_at <= cutoff),
        ~foreign_link,
    ).order_by(MCPGrant.expires_at, MCPGrant.id).limit(batch_size)))
    link_count = grant_count = 0
    if grants:
        link_count = db.execute(delete(MCPCodeGrant).where(
            MCPCodeGrant.grant_id.in_(grants),
        ).execution_options(synchronize_session=False)).rowcount
        grant_count = db.execute(delete(MCPGrant).where(
            MCPGrant.user_id == user_id, MCPGrant.id.in_(grants),
        ).execution_options(synchronize_session=False)).rowcount

    # A consumed code can outlive its own expiry. Do not delete any code
    # with a retained grant link, including a recently revoked/expired one.
    linked = exists(select(MCPCodeGrant.code_id).where(MCPCodeGrant.code_id == Code.id))
    codes = list(db.scalars(select(Code.id).where(
        Code.user_id == user_id, Code.expires_at <= cutoff,
        or_(Code.consumed_at.is_(None), Code.consumed_at <= cutoff),
        or_(Code.revoked_at.is_(None), Code.revoked_at <= cutoff),
        ~linked,
    ).order_by(Code.expires_at, Code.id).limit(batch_size)))
    code_count = 0
    if codes:
        code_count = db.execute(delete(Code).where(
            Code.user_id == user_id, Code.id.in_(codes),
        ).execution_options(synchronize_session=False)).rowcount

    # The grace window exceeds the five-minute consent creation limit.
    # Recent decisions and pending/unexpired transactions remain untouched.
    consents = list(db.scalars(select(MCPConsent.id).where(
        MCPConsent.user_id == user_id, MCPConsent.expires_at <= cutoff,
        or_(MCPConsent.decided_at.is_(None), MCPConsent.decided_at <= cutoff),
    ).order_by(MCPConsent.expires_at, MCPConsent.id).limit(batch_size)))
    consent_count = 0
    if consents:
        consent_count = db.execute(delete(MCPConsent).where(
            MCPConsent.user_id == user_id, MCPConsent.id.in_(consents),
        ).execution_options(synchronize_session=False)).rowcount

    affected = consent_count + code_count + grant_count + link_count
    if affected:
        record_mcp_security_event(
            db, event=SecurityEvent.CREDENTIAL_CLEANUP, actor_kind=ActorKind.MAINTENANCE,
            subject_user_id=user_id, affected_count=affected,
        )
    return MCPCleanupResult(consent_count, code_count, grant_count, link_count)


# Proposed initial policy for the controlled development fixture. Never
# expire unfamiliar event types automatically: review their retention first.
TOOL_AUDIT_RETENTION = timedelta(days=90)
LIFECYCLE_AUDIT_RETENTION = timedelta(days=365)
MAX_AUDIT_BATCH_SIZE = 500
LIFECYCLE_EVENTS = frozenset({
    SecurityEvent.CONSENT_APPROVED.value, SecurityEvent.CONSENT_DENIED.value,
    SecurityEvent.CODE_ISSUED.value, SecurityEvent.GRANT_ISSUED.value,
    SecurityEvent.CODE_REPLAY.value, SecurityEvent.GRANT_REVOKED.value,
    SecurityEvent.SUBJECT_INVALIDATED.value, SecurityEvent.ACCOUNT_DISABLED.value,
    SecurityEvent.ACCOUNT_REACTIVATED.value, SecurityEvent.WORKSPACE_ROLE_CHANGED.value,
    SecurityEvent.WORKSPACE_MEMBERSHIP_REMOVED.value, SecurityEvent.CREDENTIAL_CLEANUP.value,
})


def cleanup_mcp_security_events(db: Session, *, batch_size: int = MAX_AUDIT_BATCH_SIZE) -> int:
    """Remove at most one batch under the maintenance schedule lock.

    Caller must enforce the separate retention opt-in and commit or roll
    back. No request-supplied date, identity, or retention duration.
    This is time-based expiration, not a hard storage quota.
    """
    if type(batch_size) is not int or not 1 <= batch_size <= MAX_AUDIT_BATCH_SIZE:
        raise ValueError("Invalid MCP audit cleanup parameters.")
    now = utc_now()
    eligible = or_(
        (MCPSecurityEvent.event == SecurityEvent.READ_TOOL.value)
        & (MCPSecurityEvent.created_at < now - TOOL_AUDIT_RETENTION),
        MCPSecurityEvent.event.in_(LIFECYCLE_EVENTS)
        & (MCPSecurityEvent.created_at < now - LIFECYCLE_AUDIT_RETENTION),
    )
    ids = list(db.scalars(select(MCPSecurityEvent.id).where(eligible)
                          .order_by(MCPSecurityEvent.created_at, MCPSecurityEvent.id)
                          .limit(batch_size)))
    if not ids:
        return 0
    return db.execute(delete(MCPSecurityEvent).where(
        MCPSecurityEvent.id.in_(ids), eligible,
    ).execution_options(synchronize_session=False)).rowcount
