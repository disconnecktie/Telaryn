"""Verify the actual SDK transport with synthetic persisted credentials."""
from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.api import mcp_transport as transport
from app.core.config import settings
from app.core.time import utc_now
from app.db.base import Base
from app.models.mcp_grant import MCPGrant
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.mcp_authorization import PROJECT_READ, TICKET_READ
from app.services.mcp_grants import MCPBinding, issue_mcp_grant, revoke_mcp_grant

ISSUER = "https://telaryn.example.test"
CLIENT = "transport-test-client"
CALLBACK = "https://client.example.test/callback"
BINDING = MCPBinding(ISSUER, CLIENT, ISSUER + "/mcp")
META = transport.METADATA_PATH
INIT = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-11-25", "capabilities": {},
               "clientInfo": {"name": "Synthetic client", "version": "1"}},
}
HEADERS = {"Accept": "application/json, text/event-stream"}
MARKER = "DO-NOT-ECHO-TRANSPORT-INPUT"


@pytest.fixture
def fixture(monkeypatch):
    for key, value in {
        "environment": "development", "mcp_oauth_dev_enabled": True,
        "mcp_transport_dev_enabled": True, "mcp_oauth_issuer": ISSUER,
        "mcp_oauth_client_id": CLIENT, "mcp_oauth_redirect_uri": CALLBACK,
        "frontend_origins": ISSUER, "session_cookie_secure": True,
    }.items():
        monkeypatch.setattr(settings, key, value)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(transport, "SessionLocal", factory)
    with Session(engine) as db:
        user = User(email="transport-owner@example.test", display_name="Owner")
        db.add(user)
        db.flush()
        workspace = Workspace(name="Transport workspace", created_by_user_id=user.id)
        db.add(workspace)
        db.flush()
        db.add(WorkspaceMembership(user_id=user.id, workspace_id=workspace.id, role="owner"))
        db.flush()
        _, projects = issue_mcp_grant(db, user_id=user.id, workspace_id=workspace.id,
                                      scopes=frozenset({PROJECT_READ}), binding=BINDING)
        _, tickets = issue_mcp_grant(db, user_id=user.id, workspace_id=workspace.id,
                                     scopes=frozenset({TICKET_READ}), binding=BINDING)
        _, foreign = issue_mcp_grant(db, user_id=user.id, workspace_id=workspace.id,
                                     scopes=frozenset({PROJECT_READ}),
                                     binding=replace(BINDING, resource=ISSUER + "/different"))
        db.commit()
    app = FastAPI(lifespan=transport.mcp_transport_lifespan)
    transport.install_mcp_transport(app)
    try:
        with TestClient(app, base_url=ISSUER) as client:
            yield client, engine, projects, tickets, foreign
    finally:
        engine.dispose()


def headers(token=None):
    return HEADERS | ({"Authorization": "Bearer " + token} if token else {})


def post(client, token=None, message=INIT, **kwargs):
    return client.post("/mcp", json=message, headers=headers(token) | kwargs)


def test_metadata_and_auth_challenge(fixture):
    client, _, _, _, _ = fixture
    response = client.get(META)
    assert response.status_code == 200
    assert response.json() == {"resource": BINDING.resource, "authorization_servers": [ISSUER],
                               "bearer_methods_supported": ["header"],
                               "scopes_supported": [PROJECT_READ, TICKET_READ]}
    assert response.headers["cache-control"] == "no-store"
    denial = post(client)
    assert denial.status_code == 401
    assert ISSUER + META in denial.headers["www-authenticate"]
    assert denial.headers["cache-control"] == "no-store"
    # A browser cookie is never an MCP credential.
    assert post(client, Cookie=settings.session_cookie_name + "=synthetic").status_code == 401


@pytest.mark.parametrize("scope", ["projects", "tickets"])
def test_initialize_and_empty_discovery(fixture, scope):
    client, _, projects, tickets, _ = fixture
    token = projects if scope == "projects" else tickets
    response = post(client, token)
    assert response.status_code == 200, response.text
    assert response.json()["result"]["protocolVersion"] == "2025-11-25"
    assert response.json()["result"]["serverInfo"]["name"] == "Telaryn"
    assert "mcp-session-id" not in response.headers
    initialized = post(client, token, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert initialized.status_code == 202
    for method, field in (("tools/list", "tools"), ("resources/list", "resources"),
                          ("prompts/list", "prompts"), ("resources/templates/list", "resourceTemplates")):
        response = post(client, token, {"jsonrpc": "2.0", "id": 2, "method": method},
                        **{"MCP-Protocol-Version": "2025-11-25"})
        assert response.status_code == 200, response.text
        assert response.json()["result"][field] == []
    assert post(client, token, {"jsonrpc": "2.0", "id": 3, "method": "ping"}).status_code == 200
    assert client.get("/mcp", headers=headers(token)).status_code == 405
    assert client.delete("/mcp", headers=headers(token)).status_code == 405


def test_invalid_or_revoked_grants(fixture):
    client, engine, projects, tickets, foreign = fixture
    for token in ("mcp_" + "a"*64, foreign):
        response = post(client, token)
        assert response.status_code == 401
        assert token not in response.text
        assert ISSUER + META in response.headers["www-authenticate"]
    with Session(engine) as db:
        revoke_mcp_grant(db, token=projects, binding=BINDING)
        grant = db.scalar(select(MCPGrant).where(MCPGrant.scopes == TICKET_READ))
        grant.issued_at = utc_now() - timedelta(hours=2)
        grant.expires_at = utc_now() - timedelta(hours=1)
        db.commit()
    assert post(client, projects).status_code == 401
    assert post(client, tickets).status_code == 401


@pytest.mark.parametrize("change", ["membership", "disabled"])
def test_live_policy(fixture, change):
    client, engine, projects, _, _ = fixture
    assert post(client, projects).status_code == 200
    with Session(engine) as db:
        if change == "membership":
            db.delete(db.scalar(select(WorkspaceMembership)))
        else:
            db.scalar(select(User)).account_status = "disabled"
        db.commit()
    assert post(client, projects).status_code == 401


@pytest.mark.parametrize("key,value", [
    ("mcp_transport_dev_enabled", False), ("mcp_oauth_dev_enabled", False),
    ("environment", "production"), ("mcp_oauth_client_id", "changed-client"),
    ("session_cookie_secure", False),
])
def test_request_gate(fixture, monkeypatch, key, value):
    client, _, projects, _, _ = fixture
    monkeypatch.setattr(settings, key, value)
    assert post(client, projects).status_code == 404
    assert client.get(META).status_code == 404


def test_disabled_at_startup_cannot_hot_enable(fixture, monkeypatch):
    _, _, projects, _, _ = fixture
    app = FastAPI(lifespan=transport.mcp_transport_lifespan)
    transport.install_mcp_transport(app)
    monkeypatch.setattr(settings, "mcp_transport_dev_enabled", False)
    with TestClient(app, base_url=ISSUER) as client:
        assert post(client, projects).status_code == 404
        monkeypatch.setattr(settings, "mcp_transport_dev_enabled", True)
        assert post(client, projects).status_code == 404
    # Fresh SDK manager is constructed on a new lifespan.
    with TestClient(app, base_url=ISSUER) as client:
        assert post(client, projects).status_code == 200


def test_host_origin_and_session_validation(fixture):
    client, _, projects, _, _ = fixture
    assert post(client, projects, Host="foreign.example.test").status_code == 404
    assert post(client, projects, Origin="https://foreign.example.test").status_code == 403
    assert post(client, projects, Origin=ISSUER).status_code == 200
    assert post(client, projects, **{"Mcp-Session-Id": MARKER}).status_code == 400
    assert client.post("/mcp?token=" + MARKER, json=INIT,
                       headers=headers(projects)).status_code == 400
    response = client.post("/mcp", json=INIT, headers=[
        ("Accept", HEADERS["Accept"]), ("Authorization", "Bearer " + projects),
        ("Authorization", "Bearer " + projects)])
    assert response.status_code == 401


@pytest.mark.parametrize("body", [
    b'{"jsonrpc":"2.0","jsonrpc":"2.0"}',
    b'[{"jsonrpc":"2.0","method":"ping","id":1}]',
    b'{"jsonrpc":"2.0","method":"initialize","id":1,"params":{"clientInfo":"DO-NOT-ECHO-TRANSPORT-INPUT"}}',
    b'{"jsonrpc":"2.0","method":"tools/call","id":1,"params":{"name":"DO-NOT-ECHO-TRANSPORT-INPUT"}}',
    b'{"jsonrpc":"2.0","method":"ping","id":true}',
    b'{"jsonrpc":"2.0","method":"ping","id":NaN}',
    b'\xff',
])
def test_sanitized_invalid_requests(fixture, body):
    client, _, projects, _, _ = fixture
    response = client.post("/mcp", content=body,
                           headers=headers(projects) | {"Content-Type": "application/json"})
    assert response.status_code == 400
    assert MARKER not in response.text


def test_body_bound_and_media(fixture):
    client, _, projects, _, _ = fixture
    assert client.post("/mcp", content=b"x"*(transport.MAX_BODY+1),
                       headers=headers(projects) | {"Content-Type": "application/json"}).status_code == 413
    assert client.post("/mcp", content=b"{}", headers=headers(projects)).status_code == 415
    assert post(client, projects, **{"Content-Encoding": "gzip"}).status_code == 415


def test_protocol_header_rejection(fixture):
    client, _, projects, _, _ = fixture
    response = post(client, projects, **{"MCP-Protocol-Version": MARKER})
    assert response.status_code == 400
    assert MARKER not in response.text


def test_application_wiring_and_response_protection(fixture, monkeypatch):
    import app.main as main_module

    _, _, projects, _, _ = fixture

    async def idle_worker(stop):
        await stop.wait()

    monkeypatch.setattr(main_module, "run_project_review_worker", idle_worker)
    monkeypatch.setattr(main_module, "run_work_intake_worker", idle_worker)
    monkeypatch.setattr(main_module, "maintenance_enabled", lambda: False)
    monkeypatch.setattr(main_module, "database_migration_state", lambda _url: "current")
    with TestClient(main_module.app, base_url=ISSUER) as client:
        response = post(client, projects)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert client.get(META).status_code == 200
        assert client.get("/health").status_code == 200
        monkeypatch.setattr(settings, "mcp_transport_dev_enabled", False)
        assert post(client, projects).status_code == 404
        assert client.get(META).status_code == 404
        assert client.get("/health").status_code == 200
