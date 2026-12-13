"""Explicit test-only OAuth flow and MCP bearer integration regression tests."""
from dataclasses import replace
from secrets import token_urlsafe
from urllib.parse import parse_qs, urlsplit

import pytest
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from starlette.testclient import TestClient

from auth_server import ALL, PROJECT_READ, READ, RESOURCE, Store, build_server, digest
from check_auth_mcp import Client as MCPClient, URL
from oauth_poc import CALLBACK, CLIENT_ID, ISSUER, build_authorization_app


@pytest.fixture
def env():
    store = Store()
    app = build_authorization_app(store)
    app.testing = True
    yield store, app


def browser(app, user="user-a"):
    c = app.test_client()
    if user:
        with c.session_transaction(base_url=ISSUER) as s:
            s["synthetic_user"] = user
    return c


def params(scopes=ALL):
    verifier = token_urlsafe(48)
    return verifier, {"response_type": "code", "client_id": CLIENT_ID,
                      "redirect_uri": CALLBACK, "scope": " ".join(sorted(scopes)),
                      "state": token_urlsafe(24),
                      "code_challenge": create_s256_code_challenge(verifier),
                      "code_challenge_method": "S256", "resource": RESOURCE}


def get_consent(c, query):
    return c.get("/authorize", base_url=ISSUER, query_string=query)


def approve(c, query, nonce, workspace="alpha", decision="approve"):
    return c.post("/authorize", base_url=ISSUER, query_string=query,
                  data={"consent_nonce": nonce, "workspace": workspace, "decision": decision})


def code_for(c, workspace="alpha", scopes=ALL):
    verifier, query = params(scopes)
    consent = get_consent(c, query)
    assert consent.status_code == 200
    body = consent.get_json()
    assert workspace in body["workspaces"]
    response = approve(c, query, body["consent_nonce"], workspace)
    assert response.status_code == 302
    redirect = urlsplit(response.headers["Location"])
    assert redirect._replace(query="", fragment="").geturl() == CALLBACK
    result = parse_qs(redirect.query)
    assert result["state"] == [query["state"]]
    return verifier, result["code"][0]


def exchange(c, verifier, code, **overrides):
    data = {"grant_type": "authorization_code", "client_id": CLIENT_ID,
            "redirect_uri": CALLBACK, "resource": RESOURCE,
            "code": code, "code_verifier": verifier}
    data.update(overrides)
    return c.post("/token", base_url=ISSUER, data=data)


def issue(c, workspace="alpha", scopes=ALL):
    verifier, code = code_for(c, workspace, scopes)
    response = exchange(c, verifier, code)
    assert response.status_code == 200, response.get_json()
    token = response.get_json()
    assert token["token_type"].lower() == "bearer"
    assert token["expires_in"] == 900
    assert token["resource"] == RESOURCE
    assert set(token["scope"].split()) == set(scopes)
    assert "refresh_token" not in token
    assert response.headers["Cache-Control"] == "no-store"
    return token["access_token"]


def test_metadata_and_authenticated_mcp_resource(env):
    store, app = env
    c = browser(app)
    meta = c.get("/.well-known/oauth-authorization-server", base_url=ISSUER).get_json()
    assert meta["issuer"] == ISSUER
    assert meta["code_challenge_methods_supported"] == ["S256"]
    token = issue(c)
    with TestClient(build_server(store, issuer=ISSUER).streamable_http_app(), base_url=URL) as http:
        metadata = http.get("/.well-known/oauth-protected-resource/mcp")
        assert metadata.status_code == 200
        assert metadata.json()["resource"] == RESOURCE
        assert ISSUER.rstrip("/") in [v.rstrip("/") for v in metadata.json()["authorization_servers"]]
        a = MCPClient(http, token).connect()
        assert a.call("telaryn_whoami") == {
            "user": "user-a", "workspace": "alpha", "scopes": sorted(ALL)}
        assert a.call("telaryn_get_ticket", {"reference": "TKT-001"})["title"] == "alpha ticket"


def test_workspace_consent_and_scope_enforced(env):
    store, app = env
    a = browser(app)
    b = browser(app, "user-b")
    verifier, query = params()
    response = get_consent(b, query)
    assert response.get_json()["workspaces"] == []
    assert approve(b, query, response.get_json()["consent_nonce"], "bravo").status_code == 403
    read = {READ, PROJECT_READ}
    verifier, query = params(read)
    response = get_consent(b, query)
    assert response.get_json()["workspaces"] == ["bravo"]
    assert approve(b, query, response.get_json()["consent_nonce"], "alpha").status_code == 403
    alpha, bravo, reader = issue(a), issue(a, "bravo"), issue(b, "bravo", read)
    with TestClient(build_server(store, issuer=ISSUER).streamable_http_app(), base_url=URL) as http:
        first = MCPClient(http, alpha).connect()
        second = MCPClient(http, bravo).connect()
        third = MCPClient(http, reader).connect()
        assert first.call("telaryn_whoami")["workspace"] == "alpha"
        assert second.call("telaryn_whoami")["workspace"] == "bravo"
        foreign = second.call("telaryn_get_ticket", {"reference": "TKT-001"})
        first.call("telaryn_get_ticket", {"reference": foreign["public_id"]}, error=True)
        third.call("telaryn_create_ticket", {"project_reference": "PRJ-001",
                   "title": "synthetic", "idempotency_key": "read-only"}, error=True)


@pytest.mark.parametrize("overrides", [
    {"code_challenge_method": "plain"},
    {"code_challenge_method": ""},
    {"code_challenge": ""},
    {"redirect_uri": "http://127.0.0.1:9999/foreign"},
    {"client_id": "unknown"},
    {"resource": "https://other.invalid/mcp"},
    {"scope": "admin:write"},
    {"state": ""},
])
def test_invalid_authorization_request(env, overrides):
    store, app = env
    c = browser(app)
    _, query = params()
    query.update(overrides)
    response = get_consent(c, query)
    assert response.status_code == 400
    assert not response.headers.get("Location")
    assert not store.grants


def test_missing_login_and_denied_consent(env):
    store, app = env
    _, query = params()
    assert get_consent(browser(app, None), query).status_code == 401
    c = browser(app)
    consent = get_consent(c, query).get_json()
    denied = approve(c, query, consent["consent_nonce"], decision="deny")
    assert denied.status_code == 302
    result = parse_qs(urlsplit(denied.headers["Location"]).query)
    assert result["error"] == ["access_denied"]
    assert "code" not in result
    assert not store.grants


def test_consent_tampering_and_replay(env):
    store, app = env
    c = browser(app)
    _, query = params()
    consent = get_consent(c, query).get_json()
    changed = {**query, "state": "changed"}
    assert approve(c, changed, consent["consent_nonce"]).status_code == 400
    consent = get_consent(c, query).get_json()
    assert approve(c, query, "wrong-nonce").status_code == 400
    consent = get_consent(c, query).get_json()
    # Capture the signed cookie, then simulate replay of its earlier state.
    prior = c.get_cookie("session", domain="127.0.0.1").value
    assert approve(c, query, consent["consent_nonce"]).status_code == 302
    c.set_cookie("session", prior, domain="127.0.0.1")
    assert approve(c, query, consent["consent_nonce"]).status_code == 400
    assert not store.grants


@pytest.mark.parametrize("overrides", [
    {"code_verifier": "a" * 64},
    {"code_verifier": ""},
    {"client_id": "unknown"},
    {"redirect_uri": "http://127.0.0.1:9999/foreign"},
    {"resource": "https://other.invalid/mcp"},
    {"grant_type": "refresh_token"},
    {"workspace": "bravo"},
])
def test_invalid_exchange(env, overrides):
    store, app = env
    c = browser(app)
    verifier, code = code_for(c)
    response = exchange(c, verifier, code, **overrides)
    assert response.status_code in (400, 401)
    assert "access_token" not in response.get_json()
    assert not store.grants


def test_code_replay_revokes_token(env):
    store, app = env
    c = browser(app)
    verifier, code = code_for(c)
    response = exchange(c, verifier, code)
    assert response.status_code == 200
    raw = response.get_json()["access_token"]
    with store.lock:
        assert store.validate(raw) is not None
    assert exchange(c, verifier, code).status_code == 400
    with store.lock:
        assert store.validate(raw) is None


def test_expired_code_and_membership_removal(env):
    store, app = env
    c = browser(app)
    verifier, raw = code_for(c)
    codes = app.extensions["synthetic_oauth_codes"]
    key = digest(raw)
    codes[key] = replace(codes[key], expires=0)
    assert exchange(c, verifier, raw).status_code == 400
    verifier, raw = code_for(c)
    del store.members[("user-a", "alpha")]
    assert exchange(c, verifier, raw).status_code == 400
    assert not store.grants


def test_issued_token_independent_revocation(env):
    store, app = env
    c = browser(app)
    alpha, bravo = issue(c), issue(c, "bravo")
    with TestClient(build_server(store, issuer=ISSUER).streamable_http_app(), base_url=URL) as http:
        a = MCPClient(http, alpha).connect()
        b = MCPClient(http, bravo).connect()
        store.revoke(alpha)
        assert a.request("tools/list", {}).status_code == 401
        assert b.call("telaryn_whoami")["workspace"] == "bravo"
        _, query = params()
        assert get_consent(c, query).status_code == 200
