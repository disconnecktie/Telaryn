"""Default-off MCP maintenance; one bounded transaction per tick."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
import logging

from sqlalchemy import delete, exists, or_, select, text, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.mcp_production_config import production_mcp_enabled
from app.core.diagnostics import log_diagnostic_event
from app.core.time import utc_now
from app.db.session import SessionLocal
from app.models.mcp_authorization_code import MCPAuthorizationCode as Code
from app.models.mcp_code_grant import MCPCodeGrant
from app.models.mcp_consent import MCPConsent
from app.models.mcp_grant import MCPGrant
from app.models.mcp_login_handoff import MCPLoginHandoff, MCPLoginHandoffLimit
from app.models.mcp_maintenance_state import MCPMaintenanceState
from app.models.user import User
from app.services.mcp_login_handoff import MAX_HANDOFFS
from app.services.mcp_retention import (
    MCPCleanupResult, MAX_BATCH_SIZE, RETENTION_GRACE, cleanup_mcp_credentials,
    cleanup_mcp_security_events,
)


@dataclass(frozen=True)
class MaintenanceResult:
    credentials: MCPCleanupResult
    handoffs: int
    audit_events: int = 0


def maintenance_enabled():
    return settings.environment == "development" and settings.mcp_maintenance_dev_enabled


def _candidate(db, cursor, cutoff):
    # Select an eligible existing subject, with a persistent round-robin
    # cursor so a heavily populated subject cannot monopolize the worker.
    linked = exists(select(MCPCodeGrant.code_id).where(MCPCodeGrant.code_id == Code.id))
    foreign_link = exists(select(MCPCodeGrant.code_id).join(
        Code, Code.id == MCPCodeGrant.code_id,
    ).where(MCPCodeGrant.grant_id == MCPGrant.id, Code.user_id != MCPGrant.user_id))
    candidates = select(MCPGrant.user_id.label("user_id")).where(
        MCPGrant.expires_at <= cutoff,
        or_(MCPGrant.revoked_at.is_(None), MCPGrant.revoked_at <= cutoff), ~foreign_link,
    ).union(
        select(Code.user_id).where(
            Code.expires_at <= cutoff, ~linked,
            or_(Code.consumed_at.is_(None), Code.consumed_at <= cutoff),
            or_(Code.revoked_at.is_(None), Code.revoked_at <= cutoff),
        ),
        select(MCPConsent.user_id).where(
            MCPConsent.expires_at <= cutoff,
            or_(MCPConsent.decided_at.is_(None), MCPConsent.decided_at <= cutoff),
        ),
    ).subquery()
    query = select(User.id).join(candidates, candidates.c.user_id == User.id)
    candidate = db.scalar(query.where(User.id > cursor).order_by(User.id).limit(1))
    return candidate if candidate is not None else db.scalar(query.order_by(User.id).limit(1))


def _run_due_batch(db: Session, *, interval_seconds: int, batch_size: int,
                   expire_audit: bool = False) -> MaintenanceResult | None:
    """Trusted internal primitive. Caller MUST commit or roll back.

    The schedule row is locked through the whole batch. No lease can
    expire while another worker is still deleting data. Rollback releases
    the claim and restores the cursor, deletions and audit writes together.
    """
    if (type(expire_audit) is not bool or type(interval_seconds) is not int or not 10 <= interval_seconds <= 3600
            or type(batch_size) is not int or not 1 <= batch_size <= MAX_BATCH_SIZE):
        raise ValueError("Invalid maintenance configuration.")
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SET LOCAL lock_timeout = '5s'"))
        db.execute(text("SET LOCAL statement_timeout = '15s'"))
    now = utc_now()
    claimed = db.execute(update(MCPMaintenanceState).where(
        MCPMaintenanceState.id == 1, MCPMaintenanceState.next_due_at <= now,
    ).values(last_user_id=MCPMaintenanceState.last_user_id))
    if claimed.rowcount != 1:
        if db.get(MCPMaintenanceState, 1) is None:
            raise RuntimeError("Missing MCP maintenance schedule.")
        return None
    state = db.get(MCPMaintenanceState, 1, populate_existing=True)
    subject = _candidate(db, state.last_user_id, now - RETENTION_GRACE)
    result = MCPCleanupResult()
    if subject is not None:
        result = cleanup_mcp_credentials(db, user_id=subject, batch_size=batch_size)
        state.last_user_id = subject
    # Coordinate with anonymous creation. Keep only aggregate diagnostics;
    # anonymous handoffs do not have a verified subject for audit attribution.
    locked = db.execute(update(MCPLoginHandoffLimit).where(
        MCPLoginHandoffLimit.id == 1,
    ).values(id=MCPLoginHandoffLimit.id))
    if locked.rowcount != 1:
        raise RuntimeError("Missing MCP handoff capacity lock.")
    expired = list(db.scalars(select(MCPLoginHandoff.id).where(
        MCPLoginHandoff.expires_at <= utc_now(),
    ).order_by(MCPLoginHandoff.expires_at, MCPLoginHandoff.id).limit(MAX_HANDOFFS)))
    removed = 0
    if expired:
        removed = db.execute(delete(MCPLoginHandoff).where(
            MCPLoginHandoff.id.in_(expired), MCPLoginHandoff.expires_at <= utc_now(),
        )).rowcount
    audit_removed = cleanup_mcp_security_events(db) if expire_audit else 0
    state.next_due_at = utc_now() + timedelta(seconds=interval_seconds)
    db.flush()
    return MaintenanceResult(result, removed, audit_removed)


def run_maintenance_tick():
    """Run at most one batch, only when explicitly enabled in development."""
    if not maintenance_enabled():
        return None
    return _maintenance_tick(SessionLocal, expire_audit=settings.mcp_audit_retention_dev_enabled)


def production_maintenance_enabled(app):
    return production_mcp_enabled(app) and settings.mcp_production_maintenance_enabled


def run_production_maintenance_tick(app, factory):
    """Only the explicitly enabled dedicated listener may run this worker."""
    if not production_maintenance_enabled(app):
        return None
    # Audit retention requires a separate production policy decision.
    return _maintenance_tick(factory, expire_audit=False)


def _maintenance_tick(factory, *, expire_audit):
    with factory() as db:
        try:
            result = _run_due_batch(db, interval_seconds=settings.mcp_maintenance_interval_seconds,
                                    batch_size=settings.mcp_maintenance_batch_size,
                                    expire_audit=expire_audit)
            db.commit()
        except Exception:
            db.rollback()
            raise
    if result is not None:
        log_diagnostic_event("mcp_maintenance_completed", outcome="success",
                             audit_events_expired=result.audit_events)
    return result


async def run_mcp_maintenance_worker(stop_event: asyncio.Event) -> None:
    """Wait between ticks; finish an in-flight transaction before shutdown."""
    await _run_worker(stop_event, maintenance_enabled, run_maintenance_tick)


async def run_production_maintenance_worker(stop_event, app, factory):
    await _run_worker(stop_event, lambda: production_maintenance_enabled(app),
                      lambda: run_production_maintenance_tick(app, factory))


async def _run_worker(stop_event, enabled, tick):
    while not stop_event.is_set() and enabled():
        try:
            await asyncio.to_thread(tick)
        except Exception as error:
            # Never log exception messages/SQL or credential values.
            log_diagnostic_event("mcp_maintenance_failed", level=logging.ERROR,
                                 outcome="failure", exception_type=type(error).__name__)
        try:
            await asyncio.wait_for(stop_event.wait(),
                                   timeout=settings.mcp_maintenance_interval_seconds)
        except TimeoutError:
            pass
