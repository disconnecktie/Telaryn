"""Verify authenticated consent decisions without exposing an HTTP endpoint."""
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.core.time import utc_now
from app.db.base import Base
from app.models.mcp_authorization_code import MCPAuthorizationCode as Code
from app.models.mcp_consent import MCPConsent
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.auth import AuthContext, create_auth_session
from app.services.mcp_authorization import MCPAccessDenied, READ_SCOPES, PROJECT_READ
from app.services.mcp_codes import MCPCodeRegistration, exchange_mcp_code
from app.services.mcp_consent import begin_mcp_consent, read_mcp_consent, decide_mcp_consent
from app.services.mcp_grants import (
    MCPBinding, verify_mcp_grant, lock_mcp_grant_subject, revoke_mcp_grants_for_subject,
)

BINDING = MCPBinding("https://auth.example.test/", "consent-test", "https://mcp.example.test/mcp")
REGISTRATION = MCPCodeRegistration(BINDING, "https://client.example.test/callback")
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
REQUEST = dict(registration=REGISTRATION, client_id=BINDING.client_id,
               resource=BINDING.resource, redirect_uri=REGISTRATION.redirect_uri)


@pytest.fixture
def subject():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            user = User(email="consent-owner@example.test", display_name="Owner")
            other = User(email="consent-other@example.test", display_name="Other")
            db.add_all([user, other])
            db.flush()
            alpha, bravo, limited, foreign = [
                Workspace(name=name, created_by_user_id=creator.id)
                for name, creator in (("Alpha", user), ("Bravo", user),
                                      ("Limited", user), ("Foreign", other))
            ]
            db.add_all([alpha, bravo, limited, foreign])
            db.flush()
            db.add_all([
                WorkspaceMembership(user_id=user.id, workspace_id=alpha.id, role="owner"),
                WorkspaceMembership(user_id=user.id, workspace_id=bravo.id, role="owner"),
                WorkspaceMembership(user_id=user.id, workspace_id=limited.id, role="member"),
                WorkspaceMembership(user_id=other.id, workspace_id=foreign.id, role="owner"),
            ])
            db.flush()
            browser, _ = create_auth_session(db, user, workspace_id=alpha.id)
            other_session, _ = create_auth_session(db, other, workspace_id=foreign.id)
            second, _ = create_auth_session(db, user, workspace_id=alpha.id)
            auth = AuthContext(user=user, workspace=alpha, session=browser)
            alternate = AuthContext(user=user, workspace=alpha, session=second)
            outsider = AuthContext(user=other, workspace=foreign, session=other_session)
            db.commit()
            yield db, auth, alternate, outsider, alpha.id, bravo.id, limited.id, foreign.id
    finally:
        engine.dispose()


def begin(db, auth, **overrides):
    args = dict(auth=auth, scopes=READ_SCOPES, state="client-state",
                code_challenge=CHALLENGE, code_challenge_method="S256", **REQUEST)
    return begin_mcp_consent(db, **(args | overrides))


def decide(db, auth, started, **overrides):
    args = dict(auth=auth, registration=REGISTRATION, handle=started.handle,
                csrf=started.csrf, decision="deny")
    return decide_mcp_consent(db, **(args | overrides))


def test_approval_preserves_frozen_request_and_explicit_workspace(subject):
    db, auth, _, _, alpha, bravo, _, _ = subject
    started = begin(db, auth, scopes=frozenset({PROJECT_READ}))
    db.commit()
    row = db.scalar(select(MCPConsent))
    assert row.handle_hash == sha256(started.handle.encode()).hexdigest()
    assert row.csrf_hash == sha256(started.csrf.encode()).hexdigest()
    assert started.handle != started.csrf
    assert started.handle not in repr(started)
    assert started.csrf not in repr(started)
    assert row.expires_at - row.issued_at == timedelta(minutes=5)
    assert [w.id for w in started.view.workspaces] == [alpha, bravo]
    assert read_mcp_consent(db, auth=auth, registration=REGISTRATION,
                            handle=started.handle) == started.view
    result = decide(db, auth, started, decision="approve", workspace_id=bravo)
    db.commit()
    assert result.redirect_uri == REGISTRATION.redirect_uri
    assert result.state == "client-state"
    assert result.code and result.error is None
    assert result.code not in repr(result)
    _, token = exchange_mcp_code(db, code=result.code, code_verifier=VERIFIER, **REQUEST)
    db.commit()
    principal = verify_mcp_grant(db, token=token, binding=BINDING, required_scope=PROJECT_READ)
    assert principal.workspace_id == bravo
    assert principal.scopes == frozenset({PROJECT_READ})
    with pytest.raises(MCPAccessDenied):
        decide(db, auth, started, decision="approve", workspace_id=alpha)
    assert db.scalar(select(func.count()).select_from(Code)) == 1


def test_denial_is_terminal_and_creates_no_code(subject):
    db, auth, _, _, alpha, _, _, _ = subject
    started = begin(db, auth)
    result = decide(db, auth, started)
    db.commit()
    assert result.error == "access_denied" and result.code is None
    assert result.state == "client-state"
    assert db.scalar(select(MCPConsent.status)) == "denied"
    assert db.scalar(select(func.count()).select_from(Code)) == 0
    with pytest.raises(MCPAccessDenied):
        decide(db, auth, started, decision="approve", workspace_id=alpha)


@pytest.mark.parametrize("overrides", [
    {"client_id": "wrong"},
    {"resource": "https://wrong.example.test/mcp"},
    {"redirect_uri": "https://client.example.test/wrong"},
    {"scopes": READ_SCOPES | {"tickets:write"}},
    {"scopes": frozenset()},
    {"state": ""},
    {"state": "x"*513},
    {"state": "bad\nstate"},
    {"code_challenge_method": "plain"},
    {"code_challenge": "x"*43},
    {"auth": None},
])
def test_invalid_begin_denied(subject, overrides):
    db, auth, *_ = subject
    args = dict(auth=auth, scopes=READ_SCOPES, state="client-state",
                code_challenge=CHALLENGE, code_challenge_method="S256", **REQUEST)
    with pytest.raises(MCPAccessDenied):
        begin_mcp_consent(db, **(args | overrides))
    assert db.scalar(select(func.count()).select_from(MCPConsent)) == 0


@pytest.mark.parametrize("actor", ["same_user_other_session", "other_user"])
def test_consent_cannot_cross_session_or_user(subject, actor):
    db, auth, alternate, outsider, alpha, *_ = subject
    started = begin(db, auth)
    db.commit()
    wrong = alternate if actor == "same_user_other_session" else outsider
    with pytest.raises(MCPAccessDenied):
        read_mcp_consent(db, auth=wrong, registration=REGISTRATION, handle=started.handle)
    with pytest.raises(MCPAccessDenied):
        decide(db, wrong, started, decision="approve", workspace_id=alpha)
    db.rollback()
    assert db.scalar(select(MCPConsent.status)) == "pending"


@pytest.mark.parametrize("bad", ["missing", "bool", "limited", "foreign", "wrong_csrf", "bad_decision", "deny_with_workspace"])
def test_invalid_decision_cannot_consume_request(subject, bad):
    db, auth, _, _, alpha, _, limited, foreign = subject
    started = begin(db, auth)
    db.commit()
    args = dict(decision="approve", workspace_id=alpha)
    args.update({
        "missing": {"workspace_id": None},
        "bool": {"workspace_id": True},
        "limited": {"workspace_id": limited},
        "foreign": {"workspace_id": foreign},
        "wrong_csrf": {"csrf": "x"*64},
        "bad_decision": {"decision": "maybe"},
        "deny_with_workspace": {"decision": "deny"},
    }[bad])
    with pytest.raises(MCPAccessDenied):
        decide(db, auth, started, **args)
    db.rollback()
    assert db.scalar(select(MCPConsent.status)) == "pending"
    assert db.scalar(select(func.count()).select_from(Code)) == 0


@pytest.mark.parametrize("seconds", [300, 301, -1])
def test_consent_time_bounds(subject, monkeypatch, seconds):
    db, auth, *_ = subject
    now = utc_now()
    monkeypatch.setattr("app.services.mcp_consent.utc_now", lambda: now)
    started = begin(db, auth)
    db.commit()
    monkeypatch.setattr("app.services.mcp_consent.utc_now", lambda: now + timedelta(seconds=seconds))
    with pytest.raises(MCPAccessDenied):
        decide(db, auth, started)


@pytest.mark.parametrize("change", ["logout", "disabled", "removed", "lifecycle_revoked"])
def test_current_authorization_and_lifecycle_are_enforced(subject, change):
    db, auth, _, _, alpha, bravo, *_ = subject
    started = begin(db, auth)
    db.commit()
    if change == "logout":
        auth.session.revoked_at = utc_now()
    elif change == "disabled":
        auth.user.account_status = "disabled"
    elif change == "removed":
        db.delete(db.scalar(select(WorkspaceMembership).where(
            WorkspaceMembership.user_id == auth.user.id, WorkspaceMembership.workspace_id == bravo)))
    else:
        assert lock_mcp_grant_subject(db, user_id=auth.user.id)
        revoke_mcp_grants_for_subject(db, user_id=auth.user.id, workspace_id=bravo)
    db.commit()
    with pytest.raises(MCPAccessDenied):
        decide(db, auth, started, decision="approve", workspace_id=bravo)
    if change == "lifecycle_revoked":
        with pytest.raises(MCPAccessDenied):
            decide(db, auth, started, decision="approve", workspace_id=alpha)


def test_decision_and_code_rollback_together(subject):
    db, auth, _, _, alpha, *_ = subject
    started = begin(db, auth)
    db.commit()
    abandoned = decide(db, auth, started, decision="approve", workspace_id=alpha)
    assert abandoned.code
    db.rollback()
    assert db.scalar(select(MCPConsent.status)) == "pending"
    assert db.scalar(select(func.count()).select_from(Code)) == 0
    result = decide(db, auth, started, decision="approve", workspace_id=alpha)
    db.commit()
    assert result.code != abandoned.code


def test_consent_migration_is_additive(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ATLAS_BOOTSTRAP_USER_EMAIL", "consent-migration@example.test")
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    url = "sqlite:///" + str(tmp_path / "consent.db")
    config.set_main_option("sqlalchemy.url", url)
    assert ScriptDirectory.from_config(config).get_revision("d47e137c9a22").down_revision == "b46e137c9a21"
    command.upgrade(config, "b46e137c9a21")
    engine = create_engine(url)
    try:
        assert "mcp_consents" not in inspect(engine).get_table_names()
        command.upgrade(config, "d47e137c9a22")
        assert "mcp_consents" in inspect(engine).get_table_names()
        with Session(engine) as db:
            user = db.scalar(select(User))
            member = db.scalar(select(WorkspaceMembership).where(WorkspaceMembership.user_id == user.id))
            workspace = db.get(Workspace, member.workspace_id)
            session, _ = create_auth_session(db, user, workspace_id=workspace.id)
            started = begin(db, AuthContext(user=user, workspace=workspace, session=session))
            db.commit()
            assert started.handle
        command.downgrade(config, "b46e137c9a21")
        tables = inspect(engine).get_table_names()
        assert "mcp_consents" not in tables
        assert "mcp_authorization_codes" in tables and "mcp_grants" in tables
        command.upgrade(config, "d47e137c9a22")
        with Session(engine) as db:
            assert db.scalar(select(func.count()).select_from(MCPConsent)) == 0
    finally:
        engine.dispose()


def test_production_consent_filters_pilot_pairs_and_rechecks_decision(subject, monkeypatch):
    from app.core.config import settings

    db, auth, _, outsider, alpha, bravo, _, _ = subject
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "mcp_production_pilot_pairs", ((auth.user.id, alpha),))
    with pytest.raises(MCPAccessDenied):
        begin(db, outsider)
    db.rollback()
    assert db.scalar(select(func.count()).select_from(MCPConsent)) == 0
    started = begin(db, auth)
    db.commit()
    assert [w.id for w in started.view.workspaces] == [alpha]
    with pytest.raises(MCPAccessDenied):
        decide(db, auth, started, decision="approve", workspace_id=bravo)
    db.rollback()
    monkeypatch.setattr(settings, "mcp_production_pilot_pairs", ())
    assert read_mcp_consent(db, auth=auth, registration=REGISTRATION,
                            handle=started.handle).workspaces == ()
    with pytest.raises(MCPAccessDenied):
        decide(db, auth, started, decision="approve", workspace_id=alpha)
    db.rollback()
    assert db.scalar(select(func.count()).select_from(Code)) == 0


def test_production_code_exchange_rechecks_pilot_eligibility(subject, monkeypatch):
    from app.core.config import settings
    from app.models.mcp_grant import MCPGrant

    db, auth, _, _, alpha, *_ = subject
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "mcp_production_pilot_pairs", ((auth.user.id, alpha),))
    started = begin(db, auth)
    result = decide(db, auth, started, decision="approve", workspace_id=alpha)
    db.commit()
    monkeypatch.setattr(settings, "mcp_production_pilot_pairs", ())
    with pytest.raises(MCPAccessDenied):
        exchange_mcp_code(db, code=result.code, code_verifier=VERIFIER, **REQUEST)
    db.rollback()
    assert db.scalar(select(func.count()).select_from(MCPGrant)) == 0
