"""Verify bounded, replay-safe MCP maintenance against disposable SQLite."""
from datetime import timedelta
from hashlib import sha256

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.core.time import utc_now
from app.db.base import Base
from app.models.auth_session import AuthSession
from app.models.mcp_authorization_code import MCPAuthorizationCode as Code
from app.models.mcp_code_grant import MCPCodeGrant
from app.models.mcp_consent import MCPConsent
from app.models.mcp_grant import MCPGrant
from app.models.mcp_security_event import MCPSecurityEvent
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.auth import AuthContext, create_auth_session
from app.services.mcp_authorization import MCPAccessDenied, READ_SCOPES, TICKET_READ
from app.services.mcp_codes import MCPCodeRegistration, MCPCodeReplay, exchange_mcp_code, issue_mcp_code
from app.services.mcp_consent import begin_mcp_consent, decide_mcp_consent
from app.services.mcp_grants import MCPBinding, issue_mcp_grant, revoke_mcp_grant, verify_mcp_grant
from app.services.mcp_retention import MCPCleanupResult, RETENTION_GRACE, cleanup_mcp_credentials

BINDING = MCPBinding("https://auth.example.test/", "retention-test", "https://mcp.example.test/mcp")
REGISTRATION = MCPCodeRegistration(BINDING, "https://client.example.test/callback")
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
REQUEST = dict(registration=REGISTRATION, client_id=BINDING.client_id,
               resource=BINDING.resource, redirect_uri=REGISTRATION.redirect_uri)


@pytest.fixture(params=[False, True], ids=["sqlite-no-fk", "sqlite-fk"])
def subjects(request):
    engine = create_engine("sqlite://")
    if request.param:
        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    try:
        with Session(engine, autoflush=False) as db:
            contexts = []
            for name in ("alpha", "bravo"):
                user = User(email=f"retention-{name}@example.com", display_name=name)
                db.add(user)
                db.flush()
                workspace = Workspace(name=name, created_by_user_id=user.id)
                db.add(workspace)
                db.flush()
                db.add(WorkspaceMembership(user_id=user.id, workspace_id=workspace.id, role="owner"))
                db.flush()
                browser, _ = create_auth_session(db, user, workspace_id=workspace.id)
                contexts.append(AuthContext(user=user, workspace=workspace, session=browser))
            db.commit()
            yield db, *contexts
    finally:
        engine.dispose()


def issue(db, auth):
    return issue_mcp_code(db, auth=auth, workspace_id=auth.workspace.id,
                          scopes=READ_SCOPES, code_challenge=CHALLENGE,
                          code_challenge_method="S256", **REQUEST)


def exchange(db, raw):
    return exchange_mcp_code(db, code=raw, code_verifier=VERIFIER, **REQUEST)


def consent(db, auth, decision=None):
    started = begin_mcp_consent(db, auth=auth, scopes=READ_SCOPES,
                                state="synthetic-state", code_challenge=CHALLENGE,
                                code_challenge_method="S256", **REQUEST)
    if decision:
        decide_mcp_consent(db, auth=auth, registration=REGISTRATION,
                           handle=started.handle, csrf=started.csrf,
                           decision=decision,
                           workspace_id=auth.workspace.id if decision == "approve" else None)
    return db.scalar(select(MCPConsent).where(
        MCPConsent.handle_hash == sha256(started.handle.encode()).hexdigest()))


def code_row(db, raw):
    return db.scalar(select(Code).where(Code.code_hash == sha256(raw.encode()).hexdigest()))


def age(row, cutoff):
    row.issued_at = cutoff - timedelta(minutes=20)
    row.expires_at = cutoff
    if getattr(row, "consumed_at", None) is not None:
        row.consumed_at = cutoff - timedelta(minutes=10)
    if getattr(row, "revoked_at", None) is not None:
        row.revoked_at = cutoff
    if getattr(row, "decided_at", None) is not None:
        row.decided_at = cutoff - timedelta(minutes=10)


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


@pytest.fixture
def now(monkeypatch):
    value = utc_now()
    monkeypatch.setattr("app.services.mcp_retention.utc_now", lambda: value)
    return value


def test_old_artifacts_removed_and_live_grant_preserved(subjects, now):
    db, alpha, bravo = subjects
    cutoff = now - RETENTION_GRACE
    stale_consent = consent(db, alpha, "deny")
    fresh_consent = consent(db, alpha)
    stale_code = code_row(db, issue(db, alpha))
    live_code_raw = issue(db, alpha)
    live_grant, live_token = exchange(db, live_code_raw)
    live_code = code_row(db, live_code_raw)
    dead_raw = issue(db, alpha)
    dead_grant, dead_token = exchange(db, dead_raw)
    dead_code = code_row(db, dead_raw)
    foreign_consent = consent(db, bravo)
    foreign_code = code_row(db, issue(db, bravo))
    foreign_grant, _ = issue_mcp_grant(db, user_id=bravo.user.id,
        workspace_id=bravo.workspace.id, scopes=READ_SCOPES, binding=BINDING)
    for row in (stale_consent, stale_code, live_code, dead_code, dead_grant,
                foreign_consent, foreign_code, foreign_grant):
        age(row, cutoff)
    db.flush()
    fresh_id, live_id, dead_id = fresh_consent.id, live_grant.id, dead_grant.id
    live_code_id, dead_code_id = live_code.id, dead_code.id
    foreign_ids = foreign_consent.id, foreign_code.id, foreign_grant.id
    session_ids = alpha.session.id, bravo.session.id
    db.commit()
    assert cleanup_mcp_credentials(db, user_id=alpha.user.id) == MCPCleanupResult(1, 2, 1, 1)
    db.commit()
    db.expunge_all()
    assert db.get(MCPConsent, fresh_id) is not None
    assert db.get(MCPGrant, live_id) is not None
    assert db.get(Code, live_code_id) is not None
    assert db.get(MCPCodeGrant, live_code_id).grant_id == live_id
    assert db.get(MCPGrant, dead_id) is None
    assert db.get(Code, dead_code_id) is None
    assert db.get(MCPCodeGrant, dead_code_id) is None
    for model, identifier in zip((MCPConsent, Code, MCPGrant), foreign_ids):
        assert db.get(model, identifier) is not None
    assert all(db.get(AuthSession, identifier).revoked_at is None for identifier in session_ids)
    assert verify_mcp_grant(db, token=live_token, binding=BINDING, required_scope=TICKET_READ)
    with pytest.raises(MCPAccessDenied):
        verify_mcp_grant(db, token=dead_token, binding=BINDING, required_scope=TICKET_READ)
    with pytest.raises(MCPCodeReplay):
        exchange(db, live_code_raw)
    db.commit()
    with pytest.raises(MCPAccessDenied):
        verify_mcp_grant(db, token=live_token, binding=BINDING, required_scope=TICKET_READ)


def test_recent_revocations_and_decisions_are_retained(subjects, now):
    db, auth, _ = subjects
    cutoff = now - RETENTION_GRACE
    decided = consent(db, auth, "deny")
    raw = issue(db, auth)
    grant, token = exchange(db, raw)
    code = code_row(db, raw)
    for row in (decided, code, grant):
        age(row, cutoff)
    decided.decided_at = cutoff + timedelta(seconds=1)
    db.flush()
    revoke_mcp_grant(db, token=token, binding=BINDING)
    db.commit()
    assert cleanup_mcp_credentials(db, user_id=auth.user.id) == MCPCleanupResult()
    db.commit()
    assert count(db, MCPConsent) == count(db, Code) == count(db, MCPGrant) == count(db, MCPCodeGrant) == 1


def test_exact_grace_boundary_and_batch_limit(subjects, now):
    db, auth, _ = subjects
    cutoff = now - RETENTION_GRACE
    for _ in range(3):
        item = consent(db, auth)
        age(item, cutoff)
        db.flush()
        raw = issue(db, auth)
        grant, _ = exchange(db, raw)
        age(code_row(db, raw), cutoff)
        age(grant, cutoff)
        db.flush()
    recent = consent(db, auth)
    age(recent, cutoff + timedelta(microseconds=1))
    db.commit()
    for _ in range(3):
        assert cleanup_mcp_credentials(db, user_id=auth.user.id, batch_size=1) == MCPCleanupResult(1, 1, 1, 1)
        db.commit()
    assert cleanup_mcp_credentials(db, user_id=auth.user.id, batch_size=1) == MCPCleanupResult()
    db.commit()
    assert count(db, MCPConsent) == 1
    assert count(db, Code) == count(db, MCPGrant) == count(db, MCPCodeGrant) == 0


def test_cleanup_rollback_preserves_every_artifact(subjects, now):
    db, auth, _ = subjects
    item = consent(db, auth)
    raw = issue(db, auth)
    grant, _ = exchange(db, raw)
    for row in (item, code_row(db, raw), grant):
        age(row, now - RETENTION_GRACE)
    db.commit()
    assert cleanup_mcp_credentials(db, user_id=auth.user.id) == MCPCleanupResult(1, 1, 1, 1)
    db.rollback()
    assert count(db, MCPConsent) == count(db, Code) == count(db, MCPGrant) == count(db, MCPCodeGrant) == 1
    assert cleanup_mcp_credentials(db, user_id=auth.user.id) == MCPCleanupResult(1, 1, 1, 1)
    db.commit()


def test_corrupt_cross_subject_link_is_not_removed(subjects, now):
    db, alpha, bravo = subjects
    raw = issue(db, alpha)
    code = code_row(db, raw)
    grant, _ = issue_mcp_grant(db, user_id=bravo.user.id, workspace_id=bravo.workspace.id,
                              scopes=READ_SCOPES, binding=BINDING)
    age(code, now - RETENTION_GRACE)
    age(grant, now - RETENTION_GRACE)
    db.add(MCPCodeGrant(code_id=code.id, grant_id=grant.id))
    db.commit()
    assert cleanup_mcp_credentials(db, user_id=alpha.user.id) == MCPCleanupResult()
    assert cleanup_mcp_credentials(db, user_id=bravo.user.id) == MCPCleanupResult()
    db.commit()
    assert count(db, Code) == count(db, MCPGrant) == count(db, MCPCodeGrant) == 1


@pytest.mark.parametrize("user_id,batch_size", [(0, 1), (True, 1), (1, 0), (1, 101), (1, True)])
def test_invalid_cleanup_parameters_fail_closed(subjects, user_id, batch_size):
    db, _, _ = subjects
    with pytest.raises(ValueError):
        cleanup_mcp_credentials(db, user_id=user_id, batch_size=batch_size)


def test_missing_subject_is_noop(subjects):
    db, _, _ = subjects
    assert cleanup_mcp_credentials(db, user_id=999999) == MCPCleanupResult()


def test_cleanup_preserves_audit_history_and_rolls_back_with_audit(subjects, now):
    db, auth, _ = subjects
    item = consent(db, auth, "deny")
    raw = issue(db, auth)
    grant, _ = exchange(db, raw)
    for row in (item, code_row(db, raw), grant):
        age(row, now - RETENTION_GRACE)
    db.commit()
    before = count(db, MCPSecurityEvent)
    assert before == 3
    assert cleanup_mcp_credentials(db, user_id=auth.user.id) == MCPCleanupResult(1, 1, 1, 1)
    assert count(db, MCPSecurityEvent) == before + 1
    db.rollback()
    assert count(db, MCPSecurityEvent) == before
    assert count(db, MCPGrant) == 1
    assert cleanup_mcp_credentials(db, user_id=auth.user.id) == MCPCleanupResult(1, 1, 1, 1)
    db.commit()
    assert count(db, MCPGrant) == count(db, Code) == count(db, MCPConsent) == 0
    events = list(db.scalars(select(MCPSecurityEvent).order_by(MCPSecurityEvent.id)))
    assert [e.event for e in events] == ["consent_denied", "code_issued", "grant_issued", "credential_cleanup"]
    assert events[-1].actor_kind == "maintenance"
    assert events[-1].actor_user_id is None
    assert events[-1].subject_user_id == auth.user.id
    assert events[-1].affected_count == 4
    assert cleanup_mcp_credentials(db, user_id=auth.user.id) == MCPCleanupResult()
    db.commit()
    assert count(db, MCPSecurityEvent) == before + 1
