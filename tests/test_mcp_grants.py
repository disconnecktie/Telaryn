"""Exercise durable MCP grants using only disposable application databases."""
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.core.time import utc_now
from app.db.base import Base
from app.models.auth_session import AuthSession
from app.models.mcp_grant import MCPGrant
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.auth import create_auth_session
from app.services.mcp_authorization import MCPAccessDenied, PROJECT_READ, READ_SCOPES, TICKET_READ
from app.services.mcp_grants import MCPBinding, issue_mcp_grant, verify_mcp_grant, revoke_mcp_grant

BINDING = MCPBinding("https://auth.example.test/", "synthetic-client", "https://mcp.example.test/mcp")


@pytest.fixture
def database(tmp_path):
    url = "sqlite:///" + str(tmp_path / "grants.db")
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            user = User(email="grant-owner@example.test", display_name="Synthetic Owner")
            db.add(user)
            db.flush()
            a = Workspace(name="Alpha", created_by_user_id=user.id)
            b = Workspace(name="Bravo", created_by_user_id=user.id)
            db.add_all([a, b])
            db.flush()
            db.add_all([WorkspaceMembership(user_id=user.id, workspace_id=w.id, role="owner")
                        for w in (a, b)])
            db.flush()
            ids = (user.id, a.id, b.id)
            db.commit()
        yield engine, ids
    finally:
        engine.dispose()


def issue(db, ids, **overrides):
    args = dict(user_id=ids[0], workspace_id=ids[1], scopes=READ_SCOPES, binding=BINDING)
    return issue_mcp_grant(db, **(args | overrides))


def verify(db, token, **overrides):
    args = dict(token=token, binding=BINDING, required_scope=TICKET_READ)
    return verify_mcp_grant(db, **(args | overrides))


def test_digest_only_and_persistence_across_engine_recreation(database):
    engine, ids = database
    with Session(engine) as db:
        grant, token = issue(db, ids)
        assert grant.token_hash == sha256(token.encode("ascii")).hexdigest()
        assert token not in str(grant.__dict__)
        assert grant.expires_at - grant.issued_at == timedelta(minutes=15)
        db.commit()
    engine.dispose()
    reopened = create_engine(engine.url)
    try:
        with Session(reopened) as db:
            assert verify(db, token).workspace_id == ids[1]
            assert db.scalar(select(MCPGrant)).token_hash != token
    finally:
        reopened.dispose()


def test_grant_scope_ceiling(database):
    engine, ids = database
    with Session(engine) as db:
        _, token = issue(db, ids, scopes=frozenset({PROJECT_READ}))
        db.commit()
        assert verify(db, token, required_scope=PROJECT_READ).scopes == frozenset({PROJECT_READ})
        with pytest.raises(MCPAccessDenied):
            verify(db, token)
        with pytest.raises(MCPAccessDenied):
            verify(db, token, required_scope="tickets:write")


def test_independent_revocation_and_browser_session(database):
    engine, ids = database
    with Session(engine) as db:
        first, token = issue(db, ids)
        _, other = issue(db, ids, workspace_id=ids[2])
        _, same_workspace = issue(db, ids)
        browser, _ = create_auth_session(db, db.get(User, ids[0]), workspace_id=ids[1])
        grant_id, session_id = first.id, browser.id
        db.commit()
        assert len({token, other, same_workspace}) == 3
        assert verify(db, token).workspace_id == ids[1]
        assert verify(db, other).workspace_id == ids[2]
        revoke_mcp_grant(db, token=token, binding=BINDING)
        db.commit()
        revoked_at = db.get(MCPGrant, grant_id).revoked_at
        assert revoked_at is not None
        revoke_mcp_grant(db, token=token, binding=BINDING)
        db.commit()
        assert db.get(MCPGrant, grant_id).revoked_at == revoked_at
        with pytest.raises(MCPAccessDenied):
            verify(db, token)
        assert verify(db, other).workspace_id == ids[2]
        assert verify(db, same_workspace).workspace_id == ids[1]
        assert db.get(AuthSession, session_id).revoked_at is None


@pytest.mark.parametrize("field,value", [
    ("issuer", "https://wrong.example.test/"),
    ("client_id", "other-client"),
    ("resource", "https://wrong.example.test/mcp"),
])
def test_wrong_binding_cannot_verify_or_revoke(database, field, value):
    engine, ids = database
    wrong = replace(BINDING, **{field: value})
    with Session(engine) as db:
        _, token = issue(db, ids)
        db.commit()
        with pytest.raises(MCPAccessDenied):
            verify(db, token, binding=wrong)
        revoke_mcp_grant(db, token=token, binding=wrong)
        db.commit()
        assert verify(db, token).workspace_id == ids[1]


@pytest.mark.parametrize("token", [None, "", "browser-session", "mcp_" + "x"*64, "mcp_" + "!"*64])
def test_invalid_or_unknown_credentials(database, token):
    engine, _ = database
    with Session(engine) as db:
        with pytest.raises(MCPAccessDenied, match="^MCP access denied.$"):
            verify(db, token)
        revoke_mcp_grant(db, token=token, binding=BINDING)
        db.commit()


@pytest.mark.parametrize("state", ["expired", "expiry_boundary", "not_yet_issued"])
def test_temporal_validity(database, state, monkeypatch):
    engine, ids = database
    now = utc_now()
    monkeypatch.setattr("app.services.mcp_grants.utc_now", lambda: now)
    with Session(engine) as db:
        _, token = issue(db, ids)
        db.commit()
        later = {"expired": now + timedelta(minutes=16),
                 "expiry_boundary": now + timedelta(minutes=15),
                 "not_yet_issued": now - timedelta(seconds=1)}[state]
        monkeypatch.setattr("app.services.mcp_grants.utc_now", lambda: later)
        with pytest.raises(MCPAccessDenied):
            verify(db, token)


@pytest.mark.parametrize("change", ["disabled", "removed", "role_changed"])
def test_authoritative_membership_rechecked(database, change):
    engine, ids = database
    with Session(engine) as db:
        _, token = issue(db, ids)
        db.commit()
        assert verify(db, token).workspace_id == ids[1]
    with Session(engine) as db:
        member = db.scalar(select(WorkspaceMembership).where(
            WorkspaceMembership.user_id == ids[0], WorkspaceMembership.workspace_id == ids[1]))
        if change == "disabled":
            db.get(User, ids[0]).account_status = "disabled"
        elif change == "removed":
            db.delete(member)
        else:
            member.role = "unrecognized"
        db.commit()
    with Session(engine) as db:
        with pytest.raises(MCPAccessDenied):
            verify(db, token)


@pytest.mark.parametrize("overrides", [
    {"workspace_id": 999999},
    {"user_id": 999999},
    {"scopes": frozenset()},
    {"scopes": READ_SCOPES | {"tickets:write"}},
])
def test_denied_issuance_leaves_no_grant(database, overrides):
    engine, ids = database
    with Session(engine) as db:
        with pytest.raises(MCPAccessDenied):
            issue(db, ids, **overrides)
        assert db.scalar(select(MCPGrant)) is None


def test_rolled_back_issuance_never_authenticates(database):
    engine, ids = database
    with Session(engine) as db:
        _, token = issue(db, ids)
        db.rollback()
    with Session(engine) as db:
        with pytest.raises(MCPAccessDenied):
            verify(db, token)


def test_additive_migration_and_downgrade(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ATLAS_BOOTSTRAP_USER_EMAIL", "migration-owner@example.test")
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    url = "sqlite:///" + str(tmp_path / "migration.db")
    config.set_main_option("sqlalchemy.url", url)
    assert ScriptDirectory.from_config(config).get_revision("c7e137a94d62").down_revision == "a116b010c005"
    command.upgrade(config, "a116b010c005")
    engine = create_engine(url)
    try:
        assert "mcp_grants" not in inspect(engine).get_table_names()
        command.upgrade(config, "c7e137a94d62")
        assert "mcp_grants" in inspect(engine).get_table_names()
        with Session(engine) as db:
            user = db.scalar(select(User))
            member = db.scalar(select(WorkspaceMembership).where(WorkspaceMembership.user_id == user.id))
            ids = (user.id, member.workspace_id)
            # Historical schema predates the audit table. Exercise the old
            # credential schema only; current audit behavior is tested separately.
            with monkeypatch.context() as legacy:
                legacy.setattr("app.services.mcp_grants.record_mcp_security_event", lambda *a, **k: None)
                _, token = issue(db, ids)
            db.commit()
            assert verify(db, token).workspace_id == ids[1]
        command.downgrade(config, "a116b010c005")
        assert "mcp_grants" not in inspect(engine).get_table_names()
        with Session(engine) as db:
            assert db.get(User, ids[0]) is not None
        command.upgrade(config, "head")
        with Session(engine) as db:
            with pytest.raises(MCPAccessDenied):
                verify(db, token)
    finally:
        engine.dispose()
