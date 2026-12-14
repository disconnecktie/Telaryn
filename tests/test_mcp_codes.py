"""Verify internal authorization-code persistence and atomic exchange."""
from base64 import urlsafe_b64encode
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import create_engine, inspect, select, func
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.core.time import utc_now
from app.db.base import Base
from app.models.auth_session import AuthSession
from app.models.mcp_authorization_code import MCPAuthorizationCode as Code
from app.models.mcp_grant import MCPGrant
from app.models.mcp_code_grant import MCPCodeGrant
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.auth import AuthContext, create_auth_session
from app.services.mcp_authorization import MCPAccessDenied, READ_SCOPES, PROJECT_READ, TICKET_READ
from app.services.mcp_codes import MCPCodeRegistration, MCPCodeReplay, issue_mcp_code, exchange_mcp_code
from app.services.mcp_grants import (
    MCPBinding, issue_mcp_grant, verify_mcp_grant, lock_mcp_grant_subject, revoke_mcp_grants_for_subject,
)

BINDING = MCPBinding("https://auth.example.test/", "code-test", "https://mcp.example.test/mcp")
REGISTRATION = MCPCodeRegistration(BINDING, "https://client.example.test/callback")
# RFC 7636 public S256 test vector, not a credential.
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


@pytest.fixture
def subject():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            user = User(email="code-owner@example.test", display_name="Synthetic Owner")
            db.add(user)
            db.flush()
            alpha = Workspace(name="Alpha", created_by_user_id=user.id)
            bravo = Workspace(name="Bravo", created_by_user_id=user.id)
            foreign = Workspace(name="Foreign", created_by_user_id=user.id)
            db.add_all([alpha, bravo, foreign])
            db.flush()
            db.add_all([WorkspaceMembership(user_id=user.id, workspace_id=w.id, role="owner")
                        for w in (alpha, bravo)])
            db.flush()
            browser, _ = create_auth_session(db, user, workspace_id=alpha.id)
            auth = AuthContext(user=user, workspace=alpha, session=browser)
            db.commit()
            yield db, auth, alpha.id, bravo.id, foreign.id
    finally:
        engine.dispose()


def issue(db, auth, workspace_id, **overrides):
    args = dict(auth=auth, workspace_id=workspace_id, scopes=READ_SCOPES,
                registration=REGISTRATION, client_id=BINDING.client_id,
                resource=BINDING.resource, redirect_uri=REGISTRATION.redirect_uri,
                code_challenge=CHALLENGE, code_challenge_method="S256")
    return issue_mcp_code(db, **(args | overrides))


def exchange(db, code, **overrides):
    args = dict(code=code, registration=REGISTRATION, client_id=BINDING.client_id,
                resource=BINDING.resource, redirect_uri=REGISTRATION.redirect_uri,
                code_verifier=VERIFIER)
    return exchange_mcp_code(db, **(args | overrides))


def test_code_digest_pkce_and_exact_workspace(subject):
    db, auth, alpha, bravo, _ = subject
    assert urlsafe_b64encode(sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode() == CHALLENGE
    raw = issue(db, auth, bravo, scopes=frozenset({PROJECT_READ}))
    db.commit()
    row = db.scalar(select(Code))
    assert row.code_hash == sha256(raw.encode()).hexdigest()
    assert raw not in str(row.__dict__)
    assert row.expires_at - row.issued_at == timedelta(minutes=2)
    grant, token = exchange(db, raw)
    db.commit()
    principal = verify_mcp_grant(db, token=token, binding=BINDING, required_scope=PROJECT_READ)
    assert principal.workspace_id == bravo != alpha
    assert principal.user_id == auth.user.id
    assert principal.scopes == frozenset({PROJECT_READ})
    assert grant.workspace_id == bravo
    with pytest.raises(MCPAccessDenied):
        verify_mcp_grant(db, token=token, binding=BINDING, required_scope=TICKET_READ)
    with pytest.raises(MCPCodeReplay):
        exchange(db, raw)
    db.commit()
    with pytest.raises(MCPAccessDenied):
        verify_mcp_grant(db, token=token, binding=BINDING, required_scope=PROJECT_READ)
    assert db.scalar(select(func.count()).select_from(MCPGrant)) == 1
    assert db.scalar(select(Code.consumed_at)) is not None


@pytest.mark.parametrize("overrides", [
    {"client_id": "other"},
    {"resource": "https://other.example.test/mcp"},
    {"redirect_uri": "https://client.example.test/callback/"},
    {"code_challenge_method": "plain"},
    {"code_challenge": "x"*43},
    {"scopes": READ_SCOPES | {"tickets:write"}},
    {"scopes": frozenset()},
    {"auth": None},
])
def test_bad_approval_input_denied(subject, overrides):
    db, auth, alpha, _, _ = subject
    with pytest.raises(MCPAccessDenied):
        issue_mcp_code(db, **(dict(auth=auth, workspace_id=alpha, scopes=READ_SCOPES,
            registration=REGISTRATION, client_id=BINDING.client_id,
            resource=BINDING.resource, redirect_uri=REGISTRATION.redirect_uri,
            code_challenge=CHALLENGE, code_challenge_method="S256") | overrides))
    assert db.scalar(select(func.count()).select_from(Code)) == 0


def test_foreign_workspace_denied(subject):
    db, auth, _, _, foreign = subject
    with pytest.raises(MCPAccessDenied):
        issue(db, auth, foreign)


@pytest.mark.parametrize("overrides", [
    {"client_id": "other"},
    {"resource": "https://other.example.test/mcp"},
    {"redirect_uri": "https://client.example.test/callback/"},
    {"code_verifier": "x"*43},
    {"code_verifier": "short"},
    {"registration": MCPCodeRegistration(replace(BINDING, issuer="https://other.example.test/"),
                                         REGISTRATION.redirect_uri)},
])
def test_bad_exchange_does_not_consume_code(subject, overrides):
    db, auth, alpha, _, _ = subject
    raw = issue(db, auth, alpha)
    db.commit()
    with pytest.raises(MCPAccessDenied):
        exchange(db, raw, **overrides)
    db.rollback()
    assert db.scalar(select(Code.consumed_at)) is None
    assert db.scalar(select(func.count()).select_from(MCPGrant)) == 0
    exchange(db, raw)
    db.commit()


@pytest.mark.parametrize("seconds", [120, 121, -1])
def test_temporal_bounds(subject, monkeypatch, seconds):
    db, auth, alpha, _, _ = subject
    now = utc_now()
    monkeypatch.setattr("app.services.mcp_codes.utc_now", lambda: now)
    raw = issue(db, auth, alpha)
    db.commit()
    monkeypatch.setattr("app.services.mcp_codes.utc_now", lambda: now + timedelta(seconds=seconds))
    with pytest.raises(MCPAccessDenied):
        exchange(db, raw)


@pytest.mark.parametrize("change", ["logout", "expired_session", "disabled", "membership_removed"])
def test_live_authorization_rechecked(subject, change):
    db, auth, alpha, bravo, _ = subject
    raw = issue(db, auth, bravo)
    db.commit()
    if change == "logout":
        db.get(AuthSession, auth.session.id).revoked_at = utc_now()
    elif change == "expired_session":
        db.get(AuthSession, auth.session.id).expires_at = utc_now() - timedelta(seconds=1)
    elif change == "disabled":
        auth.user.account_status = "disabled"
    else:
        db.delete(db.scalar(select(WorkspaceMembership).where(
            WorkspaceMembership.user_id == auth.user.id, WorkspaceMembership.workspace_id == bravo)))
    db.commit()
    with pytest.raises(MCPAccessDenied):
        exchange(db, raw)


def test_revocation_of_pending_codes_is_workspace_scoped(subject):
    db, auth, alpha, bravo, _ = subject
    first = issue(db, auth, alpha)
    other = issue(db, auth, bravo)
    db.commit()
    assert lock_mcp_grant_subject(db, user_id=auth.user.id)
    revoke_mcp_grants_for_subject(db, user_id=auth.user.id, workspace_id=alpha)
    db.commit()
    with pytest.raises(MCPAccessDenied):
        exchange(db, first)
    db.rollback()
    grant, _ = exchange(db, other)
    assert grant.workspace_id == bravo
    db.commit()


def test_exchange_rollback_is_atomic(subject):
    db, auth, alpha, _, _ = subject
    code = issue(db, auth, alpha)
    db.commit()
    _, abandoned = exchange(db, code)
    db.rollback()
    assert db.scalar(select(Code.consumed_at)) is None
    with pytest.raises(MCPAccessDenied):
        verify_mcp_grant(db, token=abandoned, binding=BINDING, required_scope=TICKET_READ)
    _, token = exchange(db, code)
    db.commit()
    assert verify_mcp_grant(db, token=token, binding=BINDING, required_scope=TICKET_READ).workspace_id == alpha


@pytest.mark.parametrize("uri", ["http://client.example.test/callback",
                                "https://client.example.test/*",
                                "https://client.example.test/callback#fragment",
                                "https://user@client.example.test/callback"])
def test_registration_requires_exact_https_callback(uri):
    with pytest.raises(ValueError):
        MCPCodeRegistration(BINDING, uri)


def test_code_migration_is_additive(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ATLAS_BOOTSTRAP_USER_EMAIL", "code-migration@example.test")
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    url = "sqlite:///" + str(tmp_path / "code-migration.db")
    config.set_main_option("sqlalchemy.url", url)
    assert ScriptDirectory.from_config(config).get_revision("b46e137c9a21").down_revision == "c7e137a94d62"
    command.upgrade(config, "c7e137a94d62")
    engine = create_engine(url)
    try:
        assert "mcp_grants" in inspect(engine).get_table_names()
        assert "mcp_authorization_codes" not in inspect(engine).get_table_names()
        command.upgrade(config, "b46e137c9a21")
        assert "mcp_authorization_codes" in inspect(engine).get_table_names()
        with Session(engine) as db:
            user = db.scalar(select(User))
            membership = db.scalar(select(WorkspaceMembership).where(WorkspaceMembership.user_id == user.id))
            workspace = db.get(Workspace, membership.workspace_id)
            browser, _ = create_auth_session(db, user, workspace_id=workspace.id)
            # Historical schema predates both linkage and audit.
            with monkeypatch.context() as legacy:
                legacy.setattr("app.services.mcp_codes.record_mcp_security_event", lambda *a, **k: None)
                legacy.setattr("app.services.mcp_grants.record_mcp_security_event", lambda *a, **k: None)
                raw = issue(db, AuthContext(user=user, workspace=workspace, session=browser), workspace.id)
                db.commit()
                _, token = issue_mcp_grant(db, user_id=user.id, workspace_id=workspace.id,
                                           scopes=READ_SCOPES, binding=BINDING)
                db.commit()
        command.downgrade(config, "c7e137a94d62")
        assert "mcp_authorization_codes" not in inspect(engine).get_table_names()
        with Session(engine) as db:
            assert verify_mcp_grant(db, token=token, binding=BINDING, required_scope=TICKET_READ)
        command.upgrade(config, "head")
        with Session(engine) as db:
            with pytest.raises(MCPAccessDenied):
                exchange(db, raw)
    finally:
        engine.dispose()


def test_verified_replay_revokes_only_linked_grant(subject):
    db, auth, alpha, bravo, _ = subject
    codes = [issue(db, auth, workspace) for workspace in (alpha, alpha, bravo)]
    db.commit()
    pairs = [exchange(db, code) for code in codes]
    db.commit()
    first_id, first_token = pairs[0][0].id, pairs[0][1]
    link = db.scalar(select(MCPCodeGrant).where(MCPCodeGrant.grant_id == first_id))
    assert link.code_id == db.scalar(select(Code.id).where(
        Code.code_hash == sha256(codes[0].encode()).hexdigest()))
    with pytest.raises(MCPCodeReplay):
        exchange(db, codes[0])
    db.commit()
    revoked_at = db.get(MCPGrant, first_id).revoked_at
    assert revoked_at is not None
    with pytest.raises(MCPAccessDenied):
        verify_mcp_grant(db, token=first_token, binding=BINDING, required_scope=TICKET_READ)
    for _, token in pairs[1:]:
        verify_mcp_grant(db, token=token, binding=BINDING, required_scope=TICKET_READ)
    assert db.get(AuthSession, auth.session.id).revoked_at is None
    with pytest.raises(MCPCodeReplay):
        exchange(db, codes[0])
    db.commit()
    assert db.get(MCPGrant, first_id).revoked_at == revoked_at


@pytest.mark.parametrize("overrides", [
    {"code_verifier": "x"*43},
    {"client_id": "wrong"},
    {"redirect_uri": "https://client.example.test/other"},
    {"resource": "https://wrong.example.test/mcp"},
])
def test_unproved_replay_does_not_revoke_grant(subject, overrides):
    db, auth, alpha, *_ = subject
    code = issue(db, auth, alpha)
    db.commit()
    _, token = exchange(db, code)
    db.commit()
    with pytest.raises(MCPAccessDenied) as error:
        exchange(db, code, **overrides)
    assert not isinstance(error.value, MCPCodeReplay)
    db.commit()
    assert verify_mcp_grant(db, token=token, binding=BINDING,
                            required_scope=TICKET_READ).workspace_id == alpha


def test_replay_after_code_expiry_revokes_still_live_grant(subject, monkeypatch):
    db, auth, alpha, *_ = subject
    code = issue(db, auth, alpha)
    db.commit()
    _, token = exchange(db, code)
    db.commit()
    later = utc_now() + timedelta(minutes=3)
    monkeypatch.setattr("app.services.mcp_codes.utc_now", lambda: later)
    monkeypatch.setattr("app.services.mcp_grants.utc_now", lambda: later)
    assert verify_mcp_grant(db, token=token, binding=BINDING, required_scope=TICKET_READ)
    with pytest.raises(MCPCodeReplay):
        exchange(db, code)
    db.commit()
    with pytest.raises(MCPAccessDenied):
        verify_mcp_grant(db, token=token, binding=BINDING, required_scope=TICKET_READ)


def test_replay_revocation_requires_commit(subject):
    db, auth, alpha, *_ = subject
    code = issue(db, auth, alpha)
    db.commit()
    _, token = exchange(db, code)
    db.commit()
    with pytest.raises(MCPCodeReplay):
        exchange(db, code)
    db.rollback()
    assert verify_mcp_grant(db, token=token, binding=BINDING, required_scope=TICKET_READ)
    with pytest.raises(MCPCodeReplay):
        exchange(db, code)
    db.commit()
    with pytest.raises(MCPAccessDenied):
        verify_mcp_grant(db, token=token, binding=BINDING, required_scope=TICKET_READ)


def test_link_migration_invalidates_unlinked_and_downgraded_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ATLAS_BOOTSTRAP_USER_EMAIL", "replay-migration@example.com")
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    url = "sqlite:///" + str(tmp_path / "replay.db")
    config.set_main_option("sqlalchemy.url", url)
    assert ScriptDirectory.from_config(config).get_revision("e50e137c9a23").down_revision == "d47e137c9a22"
    command.upgrade(config, "d47e137c9a22")
    engine = create_engine(url)
    try:
        assert "mcp_code_grants" not in inspect(engine).get_table_names()
        with Session(engine) as db:
            user = db.scalar(select(User))
            member = db.scalar(select(WorkspaceMembership).where(WorkspaceMembership.user_id == user.id))
            workspace = db.get(Workspace, member.workspace_id)
            browser, _ = create_auth_session(db, user, workspace_id=workspace.id)
            auth = AuthContext(user=user, workspace=workspace, session=browser)
            # Seed the pre-audit schema without invoking its future audit writer.
            with monkeypatch.context() as legacy:
                legacy.setattr("app.services.mcp_codes.record_mcp_security_event", lambda *a, **k: None)
                legacy.setattr("app.services.mcp_grants.record_mcp_security_event", lambda *a, **k: None)
                old_code = issue(db, auth, workspace.id)
                _, old_token = issue_mcp_grant(db, user_id=user.id, workspace_id=workspace.id,
                                               scopes=READ_SCOPES, binding=BINDING)
            ids = user.id, workspace.id, browser.id
            db.commit()
        command.upgrade(config, "head")
        assert "mcp_code_grants" in inspect(engine).get_table_names()
        with Session(engine) as db:
            with pytest.raises(MCPAccessDenied):
                exchange(db, old_code)
            db.rollback()
            with pytest.raises(MCPAccessDenied):
                verify_mcp_grant(db, token=old_token, binding=BINDING, required_scope=TICKET_READ)
            auth = AuthContext(user=db.get(User, ids[0]), workspace=db.get(Workspace, ids[1]),
                               session=db.get(AuthSession, ids[2]))
            new_code = issue(db, auth, ids[1])
            _, new_token = exchange(db, new_code)
            db.commit()
            assert verify_mcp_grant(db, token=new_token, binding=BINDING, required_scope=TICKET_READ)
        command.downgrade(config, "d47e137c9a22")
        assert "mcp_code_grants" not in inspect(engine).get_table_names()
        with Session(engine) as db:
            with pytest.raises(MCPAccessDenied):
                verify_mcp_grant(db, token=new_token, binding=BINDING, required_scope=TICKET_READ)
            assert db.get(AuthSession, ids[2]).revoked_at is None
        command.upgrade(config, "head")
        with Session(engine) as db:
            assert db.scalar(select(func.count()).select_from(MCPCodeGrant)) == 0
            with pytest.raises(MCPAccessDenied):
                verify_mcp_grant(db, token=new_token, binding=BINDING, required_scope=TICKET_READ)
    finally:
        engine.dispose()
