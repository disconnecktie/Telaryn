"""Exercise deployment-admin lifecycle boundaries without exposing work content."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401 - register complete metadata
from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.auth_session import AuthSession
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.auth import hash_password
from app.models.mcp_grant import MCPGrant
from app.models.mcp_security_event import MCPSecurityEvent
from app.services.mcp_authorization import MCPAccessDenied, READ_SCOPES, TICKET_READ
from app.services.mcp_grants import (
    MCPBinding, issue_mcp_grant, verify_mcp_grant,
    lock_mcp_grant_subject, revoke_mcp_grants_for_subject,
)


ORIGIN = {"Origin": "http://localhost:5173"}
PASSWORD = "correct horse battery staple"


def setup(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = Session(engine)
    admin = User(email="admin@example.com", display_name="Admin", password_hash=hash_password(PASSWORD))
    member = User(email="member@example.com", display_name="Member", password_hash=hash_password(PASSWORD))
    db.add_all([admin, member])
    db.flush()
    workspace = Workspace(name="Private workspace", created_by_user_id=admin.id)
    db.add(workspace)
    db.flush()
    db.add_all([
        WorkspaceMembership(workspace_id=workspace.id, user_id=admin.id, role="owner"),
        WorkspaceMembership(workspace_id=workspace.id, user_id=member.id, role="owner"),
    ])
    db.commit()
    monkeypatch.setattr(settings, "deployment_administrator_ids", [admin.id])

    def test_db():
        yield db

    app.dependency_overrides[get_db] = test_db
    return engine, db, admin, member, TestClient(app), TestClient(app)


def teardown(engine, db):
    app.dependency_overrides.pop(get_db, None)
    db.close()
    engine.dispose()


def login(client, email):
    response = client.post("/auth/login", headers=ORIGIN, json={"email": email, "password": PASSWORD})
    assert response.status_code == 200


def test_lifecycle_is_deployment_admin_only_and_rejects_disabled_sessions(monkeypatch):
    engine, db, admin, member, admin_client, member_client = setup(monkeypatch)
    try:
        login(admin_client, admin.email)
        login(member_client, member.email)
        assert member_client.get("/user-management/users").status_code == 403
        listed = admin_client.get("/user-management/users?status=all")
        assert listed.status_code == 200
        item = next(item for item in listed.json()["items"] if item["id"] == member.id)
        assert set(item) == {"id", "email", "display_name", "account_status", "created_at", "disabled_at", "workspace_count"}

        disabled = admin_client.post(f"/user-management/users/{member.id}/disable", headers=ORIGIN, json={"confirmed": True})
        assert disabled.status_code == 200
        assert disabled.json()["account_status"] == "disabled"
        assert member_client.get("/auth/session").status_code == 401
        assert admin_client.post("/auth/login", headers=ORIGIN, json={"email": member.email, "password": PASSWORD}).status_code == 401
        assert db.query(AuthSession).filter_by(user_id=member.id).filter(AuthSession.revoked_at.isnot(None)).count() == 1

        restored = admin_client.post(f"/user-management/users/{member.id}/reactivate", headers=ORIGIN, json={"confirmed": True})
        assert restored.status_code == 200
        assert restored.json()["account_status"] == "active"
        assert member_client.get("/auth/session").status_code == 401
        assert admin_client.post("/auth/login", headers=ORIGIN, json={"email": member.email, "password": PASSWORD}).status_code == 200
    finally:
        teardown(engine, db)


def test_cannot_disable_self_or_last_active_workspace_owner(monkeypatch):
    engine, db, admin, member, admin_client, _ = setup(monkeypatch)
    try:
        login(admin_client, admin.email)
        own = admin_client.post(f"/user-management/users/{admin.id}/disable", headers=ORIGIN, json={"confirmed": True})
        assert own.status_code == 409

        db.query(WorkspaceMembership).filter_by(user_id=member.id).delete()
        db.commit()
        last_owner = admin_client.post(f"/user-management/users/{member.id}/disable", headers=ORIGIN, json={"confirmed": True})
        # The member no longer owns a workspace, so this succeeds.
        assert last_owner.status_code == 200

        second = User(email="second@example.com", display_name="Second", password_hash=hash_password(PASSWORD))
        db.add(second)
        db.flush()
        solo = Workspace(name="Solo", created_by_user_id=second.id)
        db.add(solo)
        db.flush()
        db.add(WorkspaceMembership(workspace_id=solo.id, user_id=second.id, role="owner"))
        db.commit()
        blocked = admin_client.post(f"/user-management/users/{second.id}/disable", headers=ORIGIN, json={"confirmed": True})
        assert blocked.status_code == 409
    finally:
        teardown(engine, db)


def test_revoke_all_sessions_preserves_active_account(monkeypatch):
    engine, db, admin, member, admin_client, member_client = setup(monkeypatch)
    try:
        login(admin_client, admin.email)
        login(member_client, member.email)
        response = admin_client.post(f"/user-management/users/{member.id}/revoke-sessions", headers=ORIGIN, json={"confirmed": True})
        assert response.status_code == 200
        assert response.json()["account_status"] == "active"
        assert response.json()["active_session_count"] == 0
        assert member_client.get("/auth/session").status_code == 401
        login(member_client, member.email)
    finally:
        teardown(engine, db)


def test_workspace_membership_management_preserves_active_owner(monkeypatch):
    engine, db, admin, member, admin_client, _ = setup(monkeypatch)
    try:
        login(admin_client, admin.email)
        workspace = db.query(Workspace).one()
        changed = admin_client.patch(
            f"/user-management/users/{member.id}/workspaces/{workspace.id}",
            headers=ORIGIN,
            json={"confirmed": True, "role": "member"},
        )
        assert changed.status_code == 200
        assert changed.json()["workspaces"] == [{"id": workspace.id, "name": workspace.name, "role": "member"}]
        removed = admin_client.request(
            "DELETE",
            f"/user-management/users/{member.id}/workspaces/{workspace.id}",
            headers=ORIGIN,
            json={"confirmed": True},
        )
        assert removed.status_code == 200
        assert removed.json()["workspaces"] == []

        solo = User(email="solo@example.com", display_name="Solo", password_hash=hash_password(PASSWORD))
        db.add(solo)
        db.flush()
        solo_workspace = Workspace(name="Solo workspace", created_by_user_id=solo.id)
        db.add(solo_workspace)
        db.flush()
        db.add(WorkspaceMembership(workspace_id=solo_workspace.id, user_id=solo.id, role="owner"))
        db.commit()
        rejected = admin_client.request(
            "DELETE",
            f"/user-management/users/{solo.id}/workspaces/{solo_workspace.id}",
            headers=ORIGIN,
            json={"confirmed": True},
        )
        assert rejected.status_code == 409
    finally:
        teardown(engine, db)


MCP_BINDING = MCPBinding("https://auth.example.test/", "lifecycle-test",
                         "https://mcp.example.test/mcp")


def issue_lifecycle_grant(db, user, workspace):
    grant, raw = issue_mcp_grant(
        db, user_id=user.id, workspace_id=workspace.id,
        scopes=READ_SCOPES, binding=MCP_BINDING,
    )
    grant_id = grant.id
    db.commit()
    return grant_id, raw


def verify_lifecycle_grant(db, raw):
    return verify_mcp_grant(db, token=raw, binding=MCP_BINDING, required_scope=TICKET_READ)


def add_shared_workspace(db, admin, member):
    workspace = Workspace(name="Second workspace", created_by_user_id=admin.id)
    db.add(workspace)
    db.flush()
    db.add_all([
        WorkspaceMembership(workspace_id=workspace.id, user_id=admin.id, role="owner"),
        WorkspaceMembership(workspace_id=workspace.id, user_id=member.id, role="owner"),
    ])
    db.commit()
    return workspace


def test_mcp_disable_reactivate_never_revives_grants(monkeypatch):
    engine, db, admin, member, client, _ = setup(monkeypatch)
    try:
        login(client, admin.email)
        alpha = db.query(Workspace).one()
        bravo = add_shared_workspace(db, admin, member)
        a_id, a = issue_lifecycle_grant(db, member, alpha)
        b_id, b = issue_lifecycle_grant(db, member, bravo)
        _, unaffected = issue_lifecycle_grant(db, admin, alpha)
        for action in ("disable", "reactivate"):
            response = client.post(
                f"/user-management/users/{member.id}/{action}",
                headers=ORIGIN, json={"confirmed": True},
            )
            assert response.status_code == 200
            for raw in (a, b):
                with pytest.raises(MCPAccessDenied):
                    verify_lifecycle_grant(db, raw)
            assert verify_lifecycle_grant(db, unaffected).user_id == admin.id
        assert db.get(MCPGrant, a_id).revoked_at is not None
        assert db.get(MCPGrant, b_id).revoked_at is not None
        _, fresh = issue_lifecycle_grant(db, member, alpha)
        assert verify_lifecycle_grant(db, fresh).workspace_id == alpha.id
    finally:
        teardown(engine, db)


@pytest.mark.parametrize("action", ["role", "remove"])
def test_mcp_membership_invalidation_stays_workspace_scoped(monkeypatch, action):
    engine, db, admin, member, client, _ = setup(monkeypatch)
    try:
        login(client, admin.email)
        alpha = db.query(Workspace).one()
        bravo = add_shared_workspace(db, admin, member)
        grant_id, raw = issue_lifecycle_grant(db, member, alpha)
        _, unaffected = issue_lifecycle_grant(db, member, bravo)
        _, admin_raw = issue_lifecycle_grant(db, admin, alpha)
        url = f"/user-management/users/{member.id}/workspaces/{alpha.id}"
        if action == "role":
            response = client.patch(url, headers=ORIGIN, json={"confirmed": True, "role": "member"})
        else:
            response = client.request("DELETE", url, headers=ORIGIN, json={"confirmed": True})
        assert response.status_code == 200
        with pytest.raises(MCPAccessDenied):
            verify_lifecycle_grant(db, raw)
        revoked_at = db.get(MCPGrant, grant_id).revoked_at
        assert revoked_at is not None
        if action == "role":
            assert client.patch(url, headers=ORIGIN, json={"confirmed": True, "role": "owner"}).status_code == 200
        else:
            db.add(WorkspaceMembership(workspace_id=alpha.id, user_id=member.id, role="owner"))
            db.commit()
        with pytest.raises(MCPAccessDenied):
            verify_lifecycle_grant(db, raw)
        assert db.get(MCPGrant, grant_id).revoked_at == revoked_at
        assert verify_lifecycle_grant(db, unaffected).workspace_id == bravo.id
        assert verify_lifecycle_grant(db, admin_raw).user_id == admin.id
        _, fresh = issue_lifecycle_grant(db, member, alpha)
        assert verify_lifecycle_grant(db, fresh).workspace_id == alpha.id
    finally:
        teardown(engine, db)


def test_mcp_noop_and_rejected_admin_actions_do_not_revoke(monkeypatch):
    engine, db, admin, member, client, member_client = setup(monkeypatch)
    try:
        login(client, admin.email)
        login(member_client, member.email)
        workspace = db.query(Workspace).one()
        _, raw = issue_lifecycle_grant(db, admin, workspace)
        url = f"/user-management/users/{admin.id}/workspaces/{workspace.id}"
        assert client.patch(url, headers=ORIGIN, json={"confirmed": True, "role": "owner"}).status_code == 200
        assert client.post(f"/user-management/users/{admin.id}/disable",
                           headers=ORIGIN, json={"confirmed": True}).status_code == 409
        assert member_client.patch(url, headers=ORIGIN,
                                   json={"confirmed": True, "role": "member"}).status_code == 403
        assert verify_lifecycle_grant(db, raw).user_id == admin.id
    finally:
        teardown(engine, db)


def test_browser_only_session_revocation_leaves_mcp_grants_active(monkeypatch):
    engine, db, admin, member, client, member_client = setup(monkeypatch)
    try:
        login(client, admin.email)
        login(member_client, member.email)
        _, raw = issue_lifecycle_grant(db, member, db.query(Workspace).one())
        response = client.post(f"/user-management/users/{member.id}/revoke-sessions",
                               headers=ORIGIN, json={"confirmed": True})
        assert response.status_code == 200
        assert member_client.get("/auth/session").status_code == 401
        assert verify_lifecycle_grant(db, raw).user_id == member.id
    finally:
        teardown(engine, db)


def test_mcp_lifecycle_rollback_preserves_grant_and_account(monkeypatch):
    engine, db, admin, member, _, _ = setup(monkeypatch)
    try:
        _, raw = issue_lifecycle_grant(db, member, db.query(Workspace).one())
        user_id = member.id
        assert lock_mcp_grant_subject(db, user_id=user_id)
        member.account_status = "disabled"
        assert revoke_mcp_grants_for_subject(db, user_id=user_id) == 1
        db.flush()
        with pytest.raises(MCPAccessDenied):
            verify_lifecycle_grant(db, raw)
        db.rollback()
        assert db.get(User, user_id).account_status == "active"
        assert verify_lifecycle_grant(db, raw).user_id == user_id
    finally:
        teardown(engine, db)


def test_mcp_audit_identifies_administrator_separately_from_subject(monkeypatch):
    engine, db, admin, member, client, _ = setup(monkeypatch)
    try:
        login(client, admin.email)
        workspace = db.query(Workspace).one()
        _, token = issue_lifecycle_grant(db, member, workspace)
        base = f"/user-management/users/{member.id}"
        assert client.post(base + "/disable", headers=ORIGIN, json={"confirmed": True}).status_code == 200
        assert client.post(base + "/reactivate", headers=ORIGIN, json={"confirmed": True}).status_code == 200
        path = base + f"/workspaces/{workspace.id}"
        for _ in range(2):
            assert client.patch(path, headers=ORIGIN, json={"confirmed": True, "role": "member"}).status_code == 200
        assert client.request("DELETE", path, headers=ORIGIN, json={"confirmed": True}).status_code == 200
        events = db.query(MCPSecurityEvent).filter_by(actor_kind="administrator").order_by(MCPSecurityEvent.id).all()
        assert [e.event for e in events] == [
            "account_disabled", "account_reactivated", "workspace_role_changed", "workspace_membership_removed",
        ]
        assert all(e.actor_user_id == admin.id and e.subject_user_id == member.id for e in events)
        assert [e.workspace_id for e in events] == [None, None, workspace.id, workspace.id]
        assert [e.affected_count for e in events] == [1, 0, 0, 0]
        with pytest.raises(MCPAccessDenied):
            verify_lifecycle_grant(db, token)
    finally:
        teardown(engine, db)
