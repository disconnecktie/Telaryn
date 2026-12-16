"""Production-mode adapter checks; all database rows are synthetic."""
from datetime import timedelta
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.api import mcp_transport
from app.core.config import Settings, settings
from app.core.mcp_production_config import PRODUCTION_COOKIE, validate_production_config
from app.db.base import Base
from app.mcp_production import create_production_app, verify_current_schema
import app.mcp_production as production
from app.models.mcp_grant import MCPGrant
from app.models.mcp_login_handoff import MCPLoginHandoffLimit
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.auth import (
    create_auth_session, hash_password, require_auth_context, require_mcp_browser_context,
)

ISSUER = "https://mcp.example.test"
CALLBACK = "https://chatgpt.com/connector/oauth/synthetic-production-test"
CLIENT = "synthetic-production-client"
PASSWORD = "synthetic-only-test-password"
HEADERS = {"X-Forwarded-Proto": "https"}
BROWSER = HEADERS | {"Origin": ISSUER}
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def configuration():
    return dict(
        environment="production", mcp_production_enabled=True,
        mcp_production_issuer=ISSUER, mcp_production_client_id=CLIENT,
        mcp_production_redirect_uri=CALLBACK, mcp_production_pilot_pairs=((1, 1),),
        database_url="postgresql+psycopg://synthetic@database.example.test/synthetic?sslmode=verify-full",
        frontend_origins=ISSUER, session_cookie_secure=True,
        session_cookie_name=PRODUCTION_COOKIE, auth_provider="local",
        ai_provider="none", openai_api_key=None, access_request_intake_enabled=False,
        mcp_oauth_dev_enabled=False, mcp_transport_dev_enabled=False,
        mcp_maintenance_dev_enabled=False, mcp_audit_retention_dev_enabled=False,
        mcp_oauth_issuer="", mcp_oauth_client_id="", mcp_oauth_redirect_uri="",
    )


def make_config(**overrides):
    values = configuration() | overrides
    for name in ("session_cookie_secure", "session_cookie_name", "frontend_origins",
                 "access_request_intake_enabled"):
        values["ATLAS_" + name.upper()] = values.pop(name)
    return Settings(_env_file=None, **values)


def test_default_off_and_valid_production_configuration():
    assert Settings.model_fields["mcp_production_enabled"].default is False
    validate_production_config(make_config())


@pytest.mark.parametrize("field,value", [
    ("environment", "development"),
    ("mcp_production_enabled", False),
    ("mcp_production_pilot_pairs", ()),
    ("mcp_oauth_dev_enabled", True),
    ("mcp_transport_dev_enabled", True),
    ("mcp_maintenance_dev_enabled", True),
    ("mcp_audit_retention_dev_enabled", True),
    ("mcp_oauth_issuer", "https://mcp-test.example.test"),
    ("mcp_production_issuer", "https://mcp-test.example.test"),
    ("mcp_production_issuer", ISSUER + "/"),
    ("mcp_production_client_id", ""),
    ("mcp_production_redirect_uri", "https://chatgpt.com/connector_platform_oauth_redirect"),
    ("mcp_production_redirect_uri", CALLBACK + "?unexpected=1"),
    ("mcp_production_redirect_uri", "https://other.example.test/connector/oauth/test"),
    ("frontend_origins", ISSUER + ",https://other.example.test"),
    ("session_cookie_secure", False),
    ("session_cookie_name", "ordinary_session"),
    ("auth_provider", "other"),
    ("ai_provider", "openai"),
    ("openai_api_key", "synthetic"),
    ("access_request_intake_enabled", True),
    ("database_url", "sqlite://"),
    ("database_url", "postgresql+psycopg://synthetic@database.example.test/synthetic?sslmode=require"),
    ("database_url", "postgresql+psycopg://synthetic@database.example.test/synthetic?sslmode=verify-full&host=other"),
])
def test_production_configuration_rejects_unsafe_values(field, value):
    config = make_config(**{field: value})
    with pytest.raises(RuntimeError, match="Invalid production MCP listener configuration"):
        validate_production_config(config)


class Hidden(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.values = {}
        self.workspaces = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "input" and values.get("type") == "hidden":
            self.values[values["name"]] = values["value"]
        if tag == "input" and values.get("name") == "workspace_id":
            self.workspaces.append(values["value"])


@pytest.fixture
def fixture(monkeypatch):
    for field, value in configuration().items():
        monkeypatch.setattr(settings, field, value)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(production, "SessionLocal", factory)
    monkeypatch.setattr(mcp_transport, "SessionLocal", factory)
    # The HTTP flow uses synthetic SQLite rows. PostgreSQL/TLS migration
    # alignment is a separate deployment gate, not claimed by these tests.
    monkeypatch.setattr(production, "verify_current_schema", lambda _factory: None)
    monkeypatch.setattr(production, "verify_runtime_boundary", lambda _factory: None)
    with Session(engine) as db:
        db.add(MCPLoginHandoffLimit(id=1))
        encoded = hash_password(PASSWORD)
        a = User(email="pilot-owner@example.com", display_name="Pilot", password_hash=encoded)
        b = User(email="pilot-other@example.com", display_name="Other", password_hash=encoded)
        db.add_all([a, b])
        db.flush()
        w = Workspace(name="Approved synthetic workspace", created_by_user_id=a.id)
        other = Workspace(name="Unapproved synthetic workspace", created_by_user_id=b.id)
        db.add_all([w, other])
        db.flush()
        db.add_all([
            WorkspaceMembership(user_id=a.id, workspace_id=w.id, role="owner"),
            WorkspaceMembership(user_id=a.id, workspace_id=other.id, role="owner"),
            WorkspaceMembership(user_id=b.id, workspace_id=other.id, role="owner"),
        ])
        db.flush()
        _, ordinary = create_auth_session(db, a, workspace_id=w.id)
        ids = (a.id, w.id, b.id, other.id)
        db.commit()
    monkeypatch.setattr(settings, "mcp_production_pilot_pairs", ((ids[0], ids[1]),))
    app = create_production_app()
    try:
        with TestClient(app, base_url=ISSUER, headers=HEADERS) as client:
            yield client, factory, ids, ordinary
    finally:
        engine.dispose()


def test_production_mode_full_oauth_and_revocation(fixture):
    client, factory, (user_id, workspace_id, _, _), ordinary = fixture
    assert client.get("/.well-known/oauth-authorization-server").json()["issuer"] == ISSUER
    assert client.get("/.well-known/oauth-protected-resource/mcp").status_code == 200
    fields = {"response_type": "code", "client_id": CLIENT, "redirect_uri": CALLBACK,
              "resource": ISSUER + "/mcp", "scope": "projects:read tickets:read",
              "state": "synthetic-state", "code_challenge": CHALLENGE, "code_challenge_method": "S256"}
    page = client.get("/mcp-oauth/authorize", params=fields)
    assert page.status_code == 200
    assert "Sign in required" in page.text
    handoff = Hidden(page.text).values["handle"]
    login = client.post("/auth/login", headers=BROWSER,
                        json={"email": "pilot-owner@example.com", "password": PASSWORD})
    assert login.status_code == 200, login.text
    assert "Secure" in login.headers["set-cookie"] and "HttpOnly" in login.headers["set-cookie"]
    assert "Domain=" not in login.headers["set-cookie"]
    token = client.cookies.get(PRODUCTION_COOKIE)
    with factory() as db:
        context = require_mcp_browser_context(session_token=token, db=db)
        assert context.user.id == user_id
        assert context.session.expires_at - context.session.created_at <= timedelta(minutes=10)
        with pytest.raises(HTTPException):
            require_auth_context(session_token=token, db=db)
        with pytest.raises(HTTPException):
            require_mcp_browser_context(session_token=ordinary, db=db)
    page = client.post("/mcp-oauth/resume", headers=BROWSER, data={"handle": handoff})
    assert page.status_code == 200, page.text
    consent = Hidden(page.text)
    assert consent.workspaces == [str(workspace_id)]
    decision = client.post("/mcp-oauth/decision", headers=BROWSER,
                           data=consent.values | {"decision": "approve", "workspace_id": str(workspace_id)},
                           follow_redirects=False)
    assert decision.status_code == 303
    location = urlsplit(decision.headers["location"])
    assert location.scheme + "://" + location.netloc + location.path == CALLBACK
    code = parse_qs(location.query)["code"][0]
    client.cookies.clear()
    redeemed = client.post("/mcp-oauth/token", data={
        "grant_type": "authorization_code", "client_id": CLIENT, "resource": ISSUER + "/mcp",
        "redirect_uri": CALLBACK, "code": code, "code_verifier": VERIFIER,
    })
    assert redeemed.status_code == 200, redeemed.text
    raw = redeemed.json()["access_token"]
    headers = HEADERS | {"Authorization": "Bearer " + raw, "Accept": "application/json, text/event-stream"}
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    response = client.post("/mcp", json=message, headers=headers)
    assert response.status_code == 200, response.text
    assert len(response.json()["result"]["tools"]) == 11
    revoked = client.post("/mcp-oauth/revoke", data={"client_id": CLIENT, "token": raw})
    assert revoked.status_code == 200
    assert client.post("/mcp", json=message, headers=headers).status_code == 401
    with factory() as db:
        assert db.scalar(select(MCPGrant.revoked_at)) is not None


def test_login_requires_eligible_identity_and_origin(fixture):
    client, factory, _, _ = fixture
    payload = {"email": "pilot-other@example.com", "password": PASSWORD}
    assert client.post("/auth/login", headers=BROWSER, json=payload).status_code == 401
    assert client.post("/auth/login", headers=HEADERS, json=payload).status_code == 403
    assert client.cookies.get(PRODUCTION_COOKIE) is None
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(MCPGrant)) == 0


@pytest.mark.parametrize("path,method", [
    ("/", "GET"), ("/health", "GET"), ("/ready", "GET"),
    ("/projects", "GET"), ("/tickets", "GET"), ("/auth/session", "GET"),
    ("/dev/reload-settings", "POST"), ("/openapi.json", "GET"),
    ("/docs", "GET"), ("/mcp/", "POST"),
])
def test_production_listener_excludes_normal_routes(fixture, path, method):
    client, _, _, _ = fixture
    response = client.request(method, path)
    assert response.status_code == 404
    assert response.headers["cache-control"] == "no-store"


def test_main_application_does_not_activate_production_routes(fixture):
    from app.main import app

    # Do not start the normal app lifespan or its background workers.
    client = TestClient(app, base_url=ISSUER)
    try:
        assert client.get("/.well-known/oauth-authorization-server").status_code == 404
        assert client.get("/.well-known/oauth-protected-resource/mcp").status_code == 404
    finally:
        client.close()


def test_schema_verification_rejects_unversioned_database():
    engine = create_engine("sqlite://")
    try:
        with pytest.raises(RuntimeError, match="migrations are not current"):
            verify_current_schema(sessionmaker(bind=engine))
    finally:
        engine.dispose()


def test_production_maintenance_default_off():
    assert Settings.model_fields["mcp_production_maintenance_enabled"].default is False


def test_offline_revocation_is_durable_and_subject_scoped(fixture, monkeypatch):
    from app.models.mcp_security_event import MCPSecurityEvent
    from app.services.mcp_authorization import READ_SCOPES, PROJECT_READ, MCPAccessDenied
    from app.services.mcp_grants import MCPBinding, issue_mcp_grant, verify_mcp_grant

    _, factory, (user_id, workspace_id, other_id, other_workspace), ordinary = fixture
    binding = MCPBinding(ISSUER, CLIENT, ISSUER + "/mcp")
    monkeypatch.setattr(settings, "mcp_production_pilot_pairs",
                        ((user_id, workspace_id), (other_id, other_workspace)))
    with factory() as db:
        _, first = issue_mcp_grant(db, user_id=user_id, workspace_id=workspace_id,
                                   scopes=READ_SCOPES, binding=binding)
        _, second = issue_mcp_grant(db, user_id=other_id, workspace_id=other_workspace,
                                    scopes=READ_SCOPES, binding=binding)
        db.commit()
    # The unit test invokes the transaction directly; actual operations must
    # stop the listener first. This flag does not prove listener shutdown.
    with pytest.raises(ValueError):
        production.revoke_subject_offline(factory, user_id=user_id, listener_stopped=False)
    with pytest.raises(ValueError):
        production.revoke_subject_offline(factory, user_id=999999, listener_stopped=True)
    assert production.revoke_subject_offline(factory, user_id=user_id, listener_stopped=True) == 1
    with factory() as db:
        with pytest.raises(MCPAccessDenied):
            verify_mcp_grant(db, token=first, binding=binding, required_scope=PROJECT_READ)
        assert verify_mcp_grant(db, token=second, binding=binding,
                                required_scope=PROJECT_READ).user_id == other_id
        assert require_auth_context(session_token=ordinary, db=db).user.id == user_id
        event = db.scalar(select(MCPSecurityEvent).where(MCPSecurityEvent.event == "subject_invalidated"))
        assert event.subject_user_id == user_id and event.affected_count == 1


def test_mcp_digest_namespace_cannot_be_used_as_ordinary_session(fixture):
    from app.services.auth import digest_mcp_browser_token, digest_session_token

    _, factory, (user_id, workspace_id, _, _), ordinary = fixture
    with factory() as db:
        user = db.get(User, user_id)
        session, token = create_auth_session(db, user, workspace_id=workspace_id, mcp_browser=True)
        assert session.token_hash == digest_mcp_browser_token(token)
        assert session.token_hash.startswith("mcp:") and len(session.token_hash) == 47
        # Simulate a forged row whose digest is computed from an ordinary raw
        # token. Even a legacy ordinary lookup only uses the 64-char hex digest.
        session.token_hash = digest_mcp_browser_token("ordinary-forged-token")
        db.commit()
        assert session.token_hash != digest_session_token("ordinary-forged-token")
        with pytest.raises(HTTPException):
            require_auth_context(session_token="ordinary-forged-token", db=db)
        assert require_auth_context(session_token=ordinary, db=db).user.id == user_id


def test_runtime_boundary_rejects_non_postgresql_database():
    engine = create_engine("sqlite://")
    try:
        with pytest.raises(RuntimeError, match="database role or session boundary is unsafe"):
            production.verify_runtime_boundary(sessionmaker(bind=engine))
    finally:
        engine.dispose()
