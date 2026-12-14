"""Exercise the default-off OAuth HTTP fixture with real application login."""
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
import app.main as main_module
from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db
from app.main import app
from app.models.mcp_authorization_code import MCPAuthorizationCode
from app.models.mcp_consent import MCPConsent
from app.models.mcp_grant import MCPGrant
from app.models.mcp_security_event import MCPSecurityEvent
from app.models.mcp_login_handoff import MCPLoginHandoff, MCPLoginHandoffLimit
from app.services.mcp_login_handoff import COOKIE_NAME, MAX_HANDOFFS
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.auth import hash_password
from app.services.mcp_authorization import PROJECT_READ, TICKET_READ, MCPAccessDenied
from app.services.mcp_grants import MCPBinding, verify_mcp_grant

ISSUER = "https://telaryn.example.test"
RESOURCE = ISSUER + "/mcp"
CLIENT = "synthetic-public-client"
CALLBACK = "https://client.example.test/callback"
ORIGIN = {"Origin": ISSUER}
PASSWORD = "correct horse battery staple"
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
STATE = "client-state&encoded=1"
AUTHORIZE = "/mcp-oauth/authorize"
DECISION = "/mcp-oauth/decision"
TOKEN = "/mcp-oauth/token"
METADATA = "/.well-known/oauth-authorization-server"
REQUEST = {
    "response_type": "code", "client_id": CLIENT, "redirect_uri": CALLBACK,
    "resource": RESOURCE, "scope": PROJECT_READ, "state": STATE,
    "code_challenge": CHALLENGE, "code_challenge_method": "S256",
}


class ConsentHTML(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.hidden = {}
        self.workspaces = []
        self.actions = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "form":
            self.actions.append((fields.get("method"), fields.get("action")))
        if tag == "input" and fields.get("type") == "hidden":
            self.hidden[fields["name"]] = fields["value"]
        if tag == "input" and fields.get("name") == "workspace_id":
            self.workspaces.append(fields)


@pytest.fixture
def fixture(monkeypatch):
    for name, value in {
        "environment": "development", "mcp_oauth_dev_enabled": True,
        "mcp_oauth_issuer": ISSUER, "mcp_oauth_client_id": CLIENT,
        "mcp_oauth_redirect_uri": CALLBACK, "frontend_origins": ISSUER,
        "session_cookie_secure": True,
    }.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(main_module, "allowed_origins", [ISSUER])
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(MCPLoginHandoffLimit(id=1))
        user = User(email="oauth-owner@example.com", display_name="Owner",
                    password_hash=hash_password(PASSWORD))
        other = User(email="oauth-other@example.com", display_name="Other",
                     password_hash=user.password_hash)
        db.add_all([user, other])
        db.flush()
        alpha, bravo, limited, foreign = [
            Workspace(name=name, created_by_user_id=creator.id)
            for name, creator in (("Alpha", user), ("<script>Bravo</script>", user),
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
        ids = (alpha.id, bravo.id, limited.id, foreign.id)
        db.commit()

    def test_db():
        with Session(engine) as db:
            yield db

    app.dependency_overrides[get_db] = test_db
    # Deliberately do not enter the application lifespan: its background
    # workers use the application engine rather than our dependency override.
    browser = TestClient(app, base_url=ISSUER)
    client = TestClient(app, base_url=ISSUER)
    try:
        yield browser, client, engine, ids
    finally:
        browser.close()
        client.close()
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()


def login(browser, email="oauth-owner@example.com"):
    response = browser.post("/auth/login", headers=ORIGIN,
                            json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text


def begin(browser, **changes):
    return browser.get(AUTHORIZE, params=REQUEST | changes, follow_redirects=False)


def approve(browser, page, workspace, **changes):
    data = ConsentHTML(page.text).hidden | {
        "decision": "approve", "workspace_id": str(workspace),
    } | changes
    return browser.post(DECISION, data=data, headers=ORIGIN, follow_redirects=False)


def redeem(client, code, **changes):
    data = {"grant_type": "authorization_code", "client_id": CLIENT,
            "resource": RESOURCE, "redirect_uri": CALLBACK, "code": code,
            "code_verifier": VERIFIER} | changes
    return client.post(TOKEN, data=data)


def count(engine, model):
    with Session(engine) as db:
        return db.scalar(select(func.count()).select_from(model))


def test_http_consent_exchange_and_replay(fixture):
    browser, client, engine, (alpha, bravo, _, _) = fixture
    login(browser)
    page = begin(browser, ui_locales="en-US")
    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["referrer-policy"] == "strict-origin"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert page.headers["x-frame-options"] == "DENY"
    assert "Read projects" in page.text and "Read tickets" not in page.text
    assert "&lt;script&gt;Bravo&lt;/script&gt;" in page.text
    assert "<script>" not in page.text
    assert "Foreign" not in page.text and "Limited" not in page.text
    parsed = ConsentHTML(page.text)
    assert {int(w["value"]) for w in parsed.workspaces} == {alpha, bravo}
    assert all("checked" not in w for w in parsed.workspaces)
    assert set(parsed.hidden) == {"handle", "csrf"}
    assert parsed.actions == [("post", DECISION), ("post", DECISION)]
    assert all(secret not in str(page.url) for secret in parsed.hidden.values())
    redirect = approve(browser, page, bravo)
    assert redirect.status_code == 303
    assert redirect.headers["referrer-policy"] == "no-referrer"
    location = urlsplit(redirect.headers["location"])
    assert location.scheme + "://" + location.netloc + location.path == CALLBACK
    params = parse_qs(location.query)
    assert params["state"] == [STATE]
    assert set(params) == {"code", "state"}
    code = params["code"][0]
    response = redeem(client, code)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    token = response.json()
    assert set(token) == {"access_token", "token_type", "expires_in", "scope"}
    assert token["expires_in"] == 900 and token["token_type"] == "Bearer"
    assert token["scope"] == PROJECT_READ
    with Session(engine) as db:
        principal = verify_mcp_grant(db, token=token["access_token"],
            binding=MCPBinding(ISSUER, CLIENT, RESOURCE), required_scope=PROJECT_READ)
        assert principal.workspace_id == bravo
        with pytest.raises(MCPAccessDenied):
            verify_mcp_grant(db, token=token["access_token"],
                binding=MCPBinding(ISSUER, CLIENT, RESOURCE), required_scope=TICKET_READ)
    assert redeem(client, code).json() == {"error": "invalid_grant"}
    with Session(engine) as db, pytest.raises(MCPAccessDenied):
        verify_mcp_grant(db, token=token["access_token"],
            binding=MCPBinding(ISSUER, CLIENT, RESOURCE), required_scope=PROJECT_READ)
    assert approve(browser, page, bravo).status_code == 400
    assert count(engine, MCPGrant) == 1


def test_denial_redirect_preserves_state_without_code(fixture):
    browser, _, engine, _ = fixture
    login(browser)
    page = begin(browser)
    response = browser.post(DECISION, data=ConsentHTML(page.text).hidden | {"decision": "deny"},
                            headers=ORIGIN, follow_redirects=False)
    assert response.status_code == 303
    assert parse_qs(urlsplit(response.headers["location"]).query) == {
        "error": ["access_denied"], "state": [STATE],
    }
    assert count(engine, MCPAuthorizationCode) == 0


@pytest.mark.parametrize("setting,value", [
    ("mcp_oauth_dev_enabled", False), ("environment", "production"),
    ("environment", "staging"), ("mcp_oauth_issuer", ISSUER + "/"),
    ("mcp_oauth_client_id", ""), ("session_cookie_secure", False),
    ("mcp_oauth_redirect_uri", CALLBACK + "?code=bad"),
    ("frontend_origins", "https://other.example.test"),
])
def test_configuration_fails_closed(fixture, monkeypatch, setting, value):
    browser, _, engine, _ = fixture
    monkeypatch.setattr(settings, setting, value)
    assert begin(browser).status_code == 404
    assert browser.get(METADATA).status_code == 404
    assert count(engine, MCPConsent) == 0


def test_default_settings_and_discovery(fixture):
    from app.core.config import Settings
    assert Settings.model_fields["mcp_oauth_dev_enabled"].default is False
    browser, _, _, _ = fixture
    metadata = browser.get(METADATA)
    assert metadata.status_code == 200
    assert metadata.json()["authorization_endpoint"] == ISSUER + AUTHORIZE
    assert metadata.json()["token_endpoint"] == ISSUER + TOKEN
    assert metadata.json()["revocation_endpoint"] == ISSUER + "/mcp-oauth/revoke"
    assert metadata.json()["revocation_endpoint_auth_methods_supported"] == ["none"]
    assert metadata.json()["code_challenge_methods_supported"] == ["S256"]
    assert metadata.json()["token_endpoint_auth_methods_supported"] == ["none"]
    assert browser.get("/mcp").status_code == 404
    assert AUTHORIZE not in browser.get("/openapi.json").json()["paths"]


def test_existing_login_required(fixture):
    browser, _, engine, _ = fixture
    response = begin(browser)
    assert response.status_code == 200
    assert "Sign in required" in response.text
    assert count(engine, MCPConsent) == 0
    assert count(engine, MCPLoginHandoff) == 1
    assert count(engine, MCPGrant) == 0
    assert count(engine, MCPAuthorizationCode) == 0
    assert "Secure" in response.headers["set-cookie"]
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "SameSite=strict" in response.headers["set-cookie"]
    assert "Domain=" not in response.headers["set-cookie"]
    assert "nonce-" in response.headers["content-security-policy"]
    assert response.headers["referrer-policy"] == "strict-origin"
    assert set(ConsentHTML(response.text).hidden) == {"handle"}


@pytest.mark.parametrize("changes", [
    {"response_type": "token"}, {"scope": "tickets:write"},
    {"scope": "projects:read projects:read"}, {"client_id": "other"},
    {"redirect_uri": "https://foreign.example.test/callback"},
    {"resource": "https://other.example.test/mcp"},
    {"code_challenge_method": "plain"}, {"state": ""},
    {"unknown": "x"}, {"ui_locales": "<script>"},
])
def test_invalid_authorization_request_never_redirects(fixture, changes):
    browser, _, engine, _ = fixture
    login(browser)
    response = begin(browser, **changes)
    assert response.status_code == 400
    assert "location" not in response.headers
    assert count(engine, MCPConsent) == 0


@pytest.mark.parametrize("suffix", ["&client_id=duplicate", "&bad=%GG", "&x=" + "a"*4096])
def test_malformed_or_large_query_rejected(fixture, suffix):
    browser, _, engine, _ = fixture
    login(browser)
    response = browser.get(AUTHORIZE + "?" + urlencode(REQUEST) + suffix,
                           follow_redirects=False)
    assert response.status_code == 400
    assert count(engine, MCPConsent) == 0


@pytest.mark.parametrize("origin", [None, "null", "https://foreign.example.test"])
def test_decision_rejects_cross_origin(fixture, origin):
    browser, _, engine, (alpha, *_) = fixture
    login(browser)
    page = begin(browser)
    headers = {} if origin is None else {"Origin": origin}
    response = browser.post(DECISION,
        data=ConsentHTML(page.text).hidden | {"decision": "approve", "workspace_id": str(alpha)},
        headers=headers, follow_redirects=False)
    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store"
    assert count(engine, MCPAuthorizationCode) == 0


@pytest.mark.parametrize("kind", ["nonce", "foreign", "limited", "scope_override", "callback_override"])
def test_decision_rejects_tampering(fixture, kind):
    browser, _, engine, (alpha, _, limited, foreign) = fixture
    login(browser)
    page = begin(browser)
    changes = {
        "nonce": {"csrf": "x"*64}, "foreign": {"workspace_id": str(foreign)},
        "limited": {"workspace_id": str(limited)}, "scope_override": {"scope": "tickets:write"},
        "callback_override": {"redirect_uri": "https://other.example.test"},
    }[kind]
    response = approve(browser, page, alpha, **changes)
    assert response.status_code == 400
    assert count(engine, MCPAuthorizationCode) == 0


def test_wrong_browser_session_cannot_approve(fixture):
    browser, other_browser, engine, (alpha, *_) = fixture
    login(browser)
    page = begin(browser)
    login(other_browser)
    assert approve(other_browser, page, alpha).status_code == 400
    assert count(engine, MCPAuthorizationCode) == 0


def test_bounded_consent_creation(fixture):
    browser, _, engine, _ = fixture
    login(browser)
    for _ in range(8):
        assert begin(browser).status_code == 200
    assert begin(browser).status_code == 429
    assert count(engine, MCPConsent) == 8


@pytest.mark.parametrize("changes,error", [
    ({"code_verifier": "x"*43}, "invalid_grant"),
    ({"redirect_uri": CALLBACK + "/wrong"}, "invalid_grant"),
    ({"client_id": "wrong"}, "invalid_client"),
    ({"grant_type": "refresh_token"}, "unsupported_grant_type"),
    ({"scope": "tickets:write"}, "invalid_request"),
])
def test_token_tampering_does_not_consume_code(fixture, changes, error):
    browser, client, engine, (alpha, *_) = fixture
    login(browser)
    page = begin(browser)
    redirect = approve(browser, page, alpha)
    code = parse_qs(urlsplit(redirect.headers["location"]).query)["code"][0]
    response = redeem(client, code, **changes)
    assert response.status_code == 400 and response.json() == {"error": error}
    assert count(engine, MCPGrant) == 0
    assert redeem(client, code).status_code == 200


def test_token_rejects_browser_and_basic_auth(fixture):
    browser, client, engine, (alpha, *_) = fixture
    login(browser)
    page = begin(browser)
    redirect = approve(browser, page, alpha)
    code = parse_qs(urlsplit(redirect.headers["location"]).query)["code"][0]
    data = {"grant_type": "authorization_code", "client_id": CLIENT,
            "resource": RESOURCE, "redirect_uri": CALLBACK, "code": code,
            "code_verifier": VERIFIER}
    assert browser.post(TOKEN, data=data, headers=ORIGIN).status_code == 400
    assert client.post(TOKEN, data=data, auth=(CLIENT, "unused")).status_code == 400
    assert count(engine, MCPGrant) == 0
    assert redeem(client, code).status_code == 200


def test_form_transport_bounds(fixture):
    _, client, engine, _ = fixture
    assert client.post(TOKEN, json={"code": "x"}).status_code == 400
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    assert client.post(TOKEN, content="code=" + "a"*8192, headers=headers).status_code == 413
    assert count(engine, MCPGrant) == 0


@pytest.mark.parametrize("base", ["http://telaryn.example.test", "https://foreign.example.test"])
def test_host_and_https_binding(fixture, base):
    _, _, _, _ = fixture
    client = TestClient(app, base_url=base)
    try:
        assert client.get(METADATA).status_code == 404
    finally:
        client.close()


def test_post_query_and_duplicate_fields_rejected(fixture):
    browser, client, engine, (alpha, *_) = fixture
    login(browser)
    page = begin(browser)
    data = ConsentHTML(page.text).hidden | {"decision": "approve", "workspace_id": str(alpha)}
    assert browser.post(DECISION + "?scope=tickets:write", data=data,
                        headers=ORIGIN, follow_redirects=False).status_code == 400
    assert browser.post(DECISION, content=urlencode(data) + "&decision=deny",
                        headers=ORIGIN | {"Content-Type": "application/x-www-form-urlencoded"},
                        follow_redirects=False).status_code == 400
    assert count(engine, MCPAuthorizationCode) == 0
    assert approve(browser, page, alpha).status_code == 303
    assert client.post(TOKEN + "?code=unexpected", data={"code": "x"}).status_code == 400


def test_disabled_token_and_decision_do_not_touch_database(fixture, monkeypatch):
    _, client, engine, _ = fixture
    monkeypatch.setattr(settings, "mcp_oauth_dev_enabled", False)
    for path in (TOKEN, DECISION):
        assert client.post(path, data={"code": "x"}).status_code == 404
    assert count(engine, MCPConsent) == 0
    assert count(engine, MCPGrant) == 0


def test_revocation_endpoint_is_independent_and_idempotent(fixture):
    browser, client, engine, (alpha, bravo, _, _) = fixture
    login(browser)
    tokens = []
    for workspace in (alpha, bravo):
        page = begin(browser)
        redirect = approve(browser, page, workspace)
        code = parse_qs(urlsplit(redirect.headers["location"]).query)["code"][0]
        response = redeem(client, code)
        assert response.status_code == 200
        tokens.append(response.json()["access_token"])
    data = {"client_id": CLIENT, "token": tokens[0], "token_type_hint": "access_token"}
    response = client.post("/mcp-oauth/revoke", data=data)
    assert response.status_code == 200 and response.content == b""
    assert response.headers["cache-control"] == "no-store"
    assert client.post("/mcp-oauth/revoke", data=data).status_code == 200
    assert browser.get("/auth/session").status_code == 200
    with Session(engine) as db:
        binding = MCPBinding(ISSUER, CLIENT, RESOURCE)
        with pytest.raises(MCPAccessDenied):
            verify_mcp_grant(db, token=tokens[0], binding=binding, required_scope=PROJECT_READ)
        assert verify_mcp_grant(db, token=tokens[1], binding=binding,
                                required_scope=PROJECT_READ).workspace_id == bravo


@pytest.mark.parametrize("bad", ["client", "browser", "basic", "origin", "query", "override"])
def test_revocation_rejects_unbound_requests(fixture, bad):
    browser, client, engine, (alpha, *_) = fixture
    login(browser)
    page = begin(browser)
    redirect = approve(browser, page, alpha)
    code = parse_qs(urlsplit(redirect.headers["location"]).query)["code"][0]
    response = redeem(client, code)
    assert response.status_code == 200
    token = response.json()["access_token"]
    data = {"client_id": CLIENT, "token": token}
    path = "/mcp-oauth/revoke"
    if bad == "client":
        response = client.post(path, data=data | {"client_id": "other"})
    elif bad == "browser":
        response = browser.post(path, data=data, headers=ORIGIN)
    elif bad == "basic":
        response = client.post(path, data=data, auth=(CLIENT, "unused"))
    elif bad == "origin":
        response = client.post(path, data=data, headers=ORIGIN)
    elif bad == "query":
        response = client.post(path + "?token=unexpected", data=data)
    else:
        response = client.post(path, data=data | {"workspace_id": str(alpha)})
    assert response.status_code == 400
    with Session(engine) as db:
        assert verify_mcp_grant(db, token=token,
            binding=MCPBinding(ISSUER, CLIENT, RESOURCE), required_scope=PROJECT_READ)


@pytest.mark.parametrize("token", ["malformed", "mcp_" + "x"*64, "mcc_" + "x"*64])
def test_unknown_revocation_is_indistinguishable(fixture, token):
    _, client, engine, _ = fixture
    response = client.post("/mcp-oauth/revoke", data={
        "client_id": CLIENT, "token": token, "token_type_hint": "unknown",
    })
    assert response.status_code == 200 and response.content == b""
    assert count(engine, MCPGrant) == 0


def test_revocation_disabled_by_default(fixture, monkeypatch):
    _, client, _, _ = fixture
    monkeypatch.setattr(settings, "mcp_oauth_dev_enabled", False)
    assert client.post("/mcp-oauth/revoke", data={
        "client_id": CLIENT, "token": "unknown",
    }).status_code == 404


@pytest.mark.parametrize("changes", [
    {"client_id": "other-client"}, {"redirect_uri": CALLBACK + "/wrong"},
    {"scope": "tickets:write"}, {"response_type": "token"},
    {"code_challenge_method": "plain"}, {"code_challenge": "bad"},
])
def test_authlib_authorization_validator_rejects_invalid_protocol(changes):
    from authlib.oauth2.rfc6749 import OAuth2Error
    from app.services.mcp_codes import MCPCodeRegistration
    from app.services.mcp_oauth_protocol import validate_authorization

    registration = MCPCodeRegistration(MCPBinding(ISSUER, CLIENT, RESOURCE), CALLBACK)
    with pytest.raises(OAuth2Error):
        validate_authorization(registration, REQUEST | changes)


def test_authlib_resolves_only_registered_read_scopes():
    from app.services.mcp_codes import MCPCodeRegistration
    from app.services.mcp_oauth_protocol import validate_authorization

    registration = MCPCodeRegistration(MCPBinding(ISSUER, CLIENT, RESOURCE), CALLBACK)
    assert validate_authorization(registration, REQUEST | {
        "scope": "tickets:read projects:read",
    }) == "projects:read tickets:read"


def test_authlib_validation_is_read_only_even_for_replay(fixture):
    from app.services.mcp_codes import MCPCodeRegistration
    from app.services.mcp_oauth_protocol import validate_token

    browser, client, engine, (alpha, *_) = fixture
    login(browser)
    redirect = approve(browser, begin(browser), alpha)
    code = parse_qs(urlsplit(redirect.headers["location"]).query)["code"][0]
    fields = {"grant_type": "authorization_code", "client_id": CLIENT,
              "resource": RESOURCE, "redirect_uri": CALLBACK, "code": code,
              "code_verifier": VERIFIER}
    binding = MCPBinding(ISSUER, CLIENT, RESOURCE)
    registration = MCPCodeRegistration(binding, CALLBACK)
    with Session(engine) as db:
        validate_token(db, registration, fields)
        db.commit()
        assert db.scalar(select(MCPAuthorizationCode.consumed_at)) is None
        assert db.scalar(select(func.count()).select_from(MCPGrant)) == 0
    response = redeem(client, code)
    assert response.status_code == 200
    token = response.json()["access_token"]
    with Session(engine) as db:
        validate_token(db, registration, fields)
        db.commit()
        assert verify_mcp_grant(db, token=token, binding=binding, required_scope=PROJECT_READ)
    # Only the authoritative HTTP exchange may persist replay revocation.
    assert redeem(client, code).json() == {"error": "invalid_grant"}
    with Session(engine) as db, pytest.raises(MCPAccessDenied):
        verify_mcp_grant(db, token=token, binding=binding, required_scope=PROJECT_READ)


def test_wrong_pkce_proof_of_consumed_code_does_not_revoke(fixture):
    browser, client, engine, (alpha, *_) = fixture
    login(browser)
    redirect = approve(browser, begin(browser), alpha)
    code = parse_qs(urlsplit(redirect.headers["location"]).query)["code"][0]
    response = redeem(client, code)
    assert response.status_code == 200
    token = response.json()["access_token"]
    assert redeem(client, code, code_verifier="x"*43).json() == {"error": "invalid_grant"}
    with Session(engine) as db:
        assert verify_mcp_grant(db, token=token,
            binding=MCPBinding(ISSUER, CLIENT, RESOURCE), required_scope=PROJECT_READ)
    assert redeem(client, code).json() == {"error": "invalid_grant"}
    with Session(engine) as db, pytest.raises(MCPAccessDenied):
        verify_mcp_grant(db, token=token,
            binding=MCPBinding(ISSUER, CLIENT, RESOURCE), required_scope=PROJECT_READ)


def test_authlib_errors_never_supply_attacker_redirect(fixture, monkeypatch):
    from authlib.oauth2.rfc6749 import InvalidRequestError

    browser, _, engine, _ = fixture
    login(browser)

    def fail(*args):
        raise InvalidRequestError(description="sensitive request detail",
                                  redirect_uri="https://foreign.example.test/callback")

    monkeypatch.setattr("app.api.mcp_oauth.validate_authorization", fail)
    response = begin(browser)
    assert response.status_code == 400
    assert response.json() == {"error": "invalid_request"}
    assert "location" not in response.headers
    assert count(engine, MCPConsent) == 0


def handoff(browser, **changes):
    response = begin(browser, **changes)
    assert response.status_code == 200
    return ConsentHTML(response.text).hidden["handle"]


def resume_handoff(browser, handle, **changes):
    return browser.post("/mcp-oauth/resume", data={"handle": handle} | changes,
                        headers=ORIGIN, follow_redirects=False)


def test_login_handoff_resumes_original_request_once(fixture):
    browser, client, engine, (_, bravo, *_) = fixture
    handle = handoff(browser, scope="tickets:read")
    assert resume_handoff(browser, handle).status_code == 401
    login(browser)
    page = resume_handoff(browser, handle)
    assert page.status_code == 200
    assert "Read tickets" in page.text and "Read projects" not in page.text
    assert count(engine, MCPLoginHandoff) == 0
    assert count(engine, MCPConsent) == 1
    assert count(engine, MCPGrant) == 0
    assert count(engine, MCPAuthorizationCode) == 0
    assert COOKIE_NAME not in browser.cookies
    assert resume_handoff(browser, handle).status_code == 400
    redirect = approve(browser, page, bravo)
    params = parse_qs(urlsplit(redirect.headers["location"]).query)
    assert params["state"] == [STATE]
    token = redeem(client, params["code"][0]).json()
    assert token["scope"] == TICKET_READ
    with Session(engine) as db:
        assert verify_mcp_grant(db, token=token["access_token"],
            binding=MCPBinding(ISSUER, CLIENT, RESOURCE), required_scope=TICKET_READ).workspace_id == bravo


@pytest.mark.parametrize("tamper", ["handle", "browser", "origin", "callback", "scope"])
def test_handoff_tampering_leaves_original_intact(fixture, tamper):
    browser, client, engine, _ = fixture
    handle = handoff(browser)
    login(browser)
    if tamper == "handle":
        response = resume_handoff(browser, "x"*64)
    elif tamper == "browser":
        login(client)
        response = resume_handoff(client, handle)
    elif tamper == "origin":
        response = browser.post("/mcp-oauth/resume", data={"handle": handle},
                                headers={"Origin": "https://foreign.example.test"})
    elif tamper == "callback":
        response = resume_handoff(browser, handle, redirect_uri=CALLBACK + "/bad")
    else:
        response = resume_handoff(browser, handle, scope="tickets:write")
    assert response.status_code in (400, 403)
    assert count(engine, MCPConsent) == 0
    assert count(engine, MCPLoginHandoff) == 1
    assert resume_handoff(browser, handle).status_code == 200


def test_expired_handoff_cannot_resume_and_is_pruned(fixture):
    from datetime import timedelta
    from app.core.time import utc_now
    browser, _, engine, _ = fixture
    handle = handoff(browser)
    with Session(engine) as db:
        row = db.scalar(select(MCPLoginHandoff))
        row.issued_at = utc_now() - timedelta(minutes=6)
        row.expires_at = utc_now() - timedelta(minutes=1)
        db.commit()
    login(browser)
    assert resume_handoff(browser, handle).status_code == 400
    assert count(engine, MCPConsent) == 0
    browser.cookies.clear()
    handoff(browser)
    assert count(engine, MCPLoginHandoff) == 1


def test_handoff_capacity_fails_closed(fixture):
    browser, _, engine, _ = fixture
    for _ in range(MAX_HANDOFFS):
        handoff(browser)
    assert begin(browser).status_code == 429
    assert count(engine, MCPLoginHandoff) == MAX_HANDOFFS
    assert count(engine, MCPConsent) == 0


def test_handoff_rejects_old_session(fixture):
    from datetime import timedelta
    from app.core.time import utc_now
    from app.models.auth_session import AuthSession
    browser, _, engine, _ = fixture
    handle = handoff(browser)
    login(browser)
    with Session(engine) as db:
        row = db.scalar(select(AuthSession))
        row.created_at = utc_now() - timedelta(days=1)
        db.commit()
    assert resume_handoff(browser, handle).status_code == 400
    assert count(engine, MCPLoginHandoff) == 1
    assert count(engine, MCPConsent) == 0


def test_handoff_registration_change_rolls_back(fixture, monkeypatch):
    browser, _, engine, _ = fixture
    handle = handoff(browser)
    login(browser)
    monkeypatch.setattr(settings, "mcp_oauth_client_id", "replacement")
    assert resume_handoff(browser, handle).status_code == 400
    assert count(engine, MCPConsent) == 0
    assert count(engine, MCPLoginHandoff) == 1
    monkeypatch.setattr(settings, "mcp_oauth_client_id", CLIENT)
    assert resume_handoff(browser, handle).status_code == 200


def test_handoff_disabled_route(fixture, monkeypatch):
    browser, _, engine, _ = fixture
    handle = handoff(browser)
    monkeypatch.setattr(settings, "mcp_oauth_dev_enabled", False)
    assert resume_handoff(browser, handle).status_code == 404
    assert count(engine, MCPConsent) == 0


def test_handoff_migration_roundtrip(tmp_path, monkeypatch):
    from pathlib import Path
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import inspect

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ATLAS_BOOTSTRAP_USER_EMAIL", "handoff-migration@example.com")
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    url = "sqlite:///" + str(tmp_path / "handoff.db")
    config.set_main_option("sqlalchemy.url", url)
    assert ScriptDirectory.from_config(config).get_revision("f53e137c9a24").down_revision == "e50e137c9a23"
    command.upgrade(config, "e50e137c9a23")
    engine = create_engine(url)
    try:
        assert "mcp_login_handoffs" not in inspect(engine).get_table_names()
        command.upgrade(config, "head")
        with Session(engine) as db:
            assert db.get(MCPLoginHandoffLimit, 1) is not None
            assert db.scalar(select(func.count()).select_from(MCPLoginHandoff)) == 0
        command.downgrade(config, "e50e137c9a23")
        tables = inspect(engine).get_table_names()
        assert "mcp_login_handoffs" not in tables
        assert "mcp_login_handoff_limit" not in tables
        assert "mcp_grants" in tables and "mcp_code_grants" in tables
        command.upgrade(config, "head")
        with Session(engine) as db:
            assert db.get(MCPLoginHandoffLimit, 1) is not None
    finally:
        engine.dispose()


def audit_rows(db):
    return list(db.scalars(select(MCPSecurityEvent).order_by(MCPSecurityEvent.id)))


def test_security_audit_http_attribution_and_secret_exclusion(fixture):
    browser, client, engine, (_, bravo, *_) = fixture
    login(browser)
    page = begin(browser)
    secrets = list(ConsentHTML(page.text).hidden.values())
    redirect = approve(browser, page, bravo)
    code = parse_qs(urlsplit(redirect.headers["location"]).query)["code"][0]
    response = redeem(client, code)
    assert response.status_code == 200
    token = response.json()["access_token"]
    assert redeem(client, code, code_verifier="x"*43).status_code == 400
    with Session(engine) as db:
        events = audit_rows(db)
        assert [e.event for e in events] == ["consent_approved", "code_issued", "grant_issued"]
        owner = db.scalar(select(User.id).where(User.email == "oauth-owner@example.com"))
        assert all(e.subject_user_id == owner and e.workspace_id == bravo for e in events)
        assert all(e.client_id == CLIENT for e in events)
        assert [(e.actor_kind, e.actor_user_id) for e in events] == [
            ("browser_user", owner), ("browser_user", owner), ("public_client", None)]
        assert events[0].consent_id is not None
        assert events[1].code_id == events[2].code_id
        assert events[2].grant_id is not None
        # Persisted fields, not arbitrary request payloads or credential hashes.
        stored = repr([{c.name: getattr(e, c.name) for c in MCPSecurityEvent.__table__.columns}
                       for e in events])
        assert all(secret not in stored for secret in [
            *secrets, code, token, VERIFIER, CHALLENGE, STATE, PASSWORD, CALLBACK,
            browser.cookies.get(settings.session_cookie_name),
        ])
    assert redeem(client, code).json() == {"error": "invalid_grant"}
    assert redeem(client, code).json() == {"error": "invalid_grant"}
    with Session(engine) as db:
        events = audit_rows(db)
        assert [e.event for e in events][-2:] == ["code_replay", "code_replay"]
        assert [e.affected_count for e in events][-2:] == [1, 0]
        assert events[-1].grant_id == events[2].grant_id
        assert events[-1].actor_user_id is None
        assert db.get(MCPGrant, events[2].grant_id).revoked_at is not None


def test_denial_and_explicit_revocation_audit_are_distinct(fixture):
    browser, client, engine, (alpha, *_) = fixture
    login(browser)
    page = begin(browser)
    denied = browser.post(DECISION, data=ConsentHTML(page.text).hidden | {"decision": "deny"},
                          headers=ORIGIN, follow_redirects=False)
    assert denied.status_code == 303
    assert count(engine, MCPGrant) == 0
    redirect = approve(browser, begin(browser), alpha)
    code = parse_qs(urlsplit(redirect.headers["location"]).query)["code"][0]
    token = redeem(client, code).json()["access_token"]
    for raw in ("unknown", token, token):
        assert client.post("/mcp-oauth/revoke", data={"client_id": CLIENT, "token": raw}).status_code == 200
    with Session(engine) as db:
        events = audit_rows(db)
        assert [e.event for e in events] == ["consent_denied", "consent_approved",
                                            "code_issued", "grant_issued", "grant_revoked"]
        assert events[0].workspace_id is None and events[0].consent_id is not None
        assert events[-1].grant_id == events[-2].grant_id
        assert events[-1].actor_kind == "public_client" and events[-1].actor_user_id is None


def test_audit_failure_rolls_back_consent_and_code(fixture, monkeypatch):
    browser, _, engine, (alpha, *_) = fixture
    login(browser)
    page = begin(browser)

    def fail(*args, **kwargs):
        raise RuntimeError("Synthetic audit write failure.")

    monkeypatch.setattr("app.services.mcp_codes.record_mcp_security_event", fail)
    response = approve(browser, page, alpha)
    assert response.status_code == 500
    with Session(engine) as db:
        assert db.scalar(select(MCPConsent.status)) == "pending"
        assert not audit_rows(db)
    assert count(engine, MCPAuthorizationCode) == 0
    assert count(engine, MCPGrant) == 0


def test_audit_failure_rolls_back_replay_revocation(fixture, monkeypatch):
    browser, client, engine, (alpha, *_) = fixture
    login(browser)
    redirect = approve(browser, begin(browser), alpha)
    code = parse_qs(urlsplit(redirect.headers["location"]).query)["code"][0]
    token = redeem(client, code).json()["access_token"]

    def fail(*args, **kwargs):
        raise RuntimeError("Synthetic audit write failure.")

    monkeypatch.setattr("app.services.mcp_codes.record_mcp_security_event", fail)
    assert redeem(client, code).status_code == 500
    with Session(engine) as db:
        assert len(audit_rows(db)) == 3
        assert verify_mcp_grant(db, token=token, binding=MCPBinding(ISSUER, CLIENT, RESOURCE),
                                required_scope=PROJECT_READ)
