"""Browser-mode login, consent and RFC 7009 regression tests (local synthetic only)."""
import re
from secrets import token_urlsafe
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from auth_server import ALL, PROJECT_READ, READ, Store, build_server, digest
from check_auth_mcp import Client as MCPClient, URL
from check_oauth_poc import approve, exchange, get_consent, params
from live_oauth_client import parse_callback
from oauth_poc import CLIENT_ID, ISSUER, build_authorization_app


@pytest.fixture
def browser_env():
    store = Store()
    passwords = {user: token_urlsafe(24) for user in store.users}
    app = build_authorization_app(store, login_hashes={
        user: digest(password) for user, password in passwords.items()})
    app.testing = True
    return store, app, passwords


def field(response, name):
    return re.search(r'name="' + name + r'" value="([^"]+)"',
                     response.get_data(as_text=True)).group(1)


def login(c, query, user, password, *, tamper=False):
    start = get_consent(c, query)
    assert start.status_code == 303
    assert start.headers["Location"] == "/authorize/login"
    page = c.get(start.headers["Location"], base_url=ISSUER)
    assert page.status_code == 200
    nonce = field(page, "nonce")
    return c.post("/authorize/login", base_url=ISSUER,
                  data={"nonce": "invalid" if tamper else nonce,
                        "user": user, "password": password})


def browser_issue(c, passwords, user, workspace, scopes):
    verifier, query = params(scopes)
    response = login(c, query, user, passwords[user])
    assert response.status_code == 303
    page = c.get(response.headers["Location"], base_url=ISSUER)
    assert page.status_code == 200
    assert "Signed in as " + user in page.get_data(as_text=True)
    consent = approve(c, query, field(page, "consent_nonce"), workspace)
    assert consent.status_code == 302
    callback = urlsplit(consent.headers["Location"])
    code = parse_callback(callback.path + "?" + callback.query, query["state"])
    token = exchange(c, verifier, code)
    assert token.status_code == 200
    return token.get_json()["access_token"]


def test_browser_login_workspace_and_revocation(browser_env):
    store, app, passwords = browser_env
    c = app.test_client()
    alpha = browser_issue(c, passwords, "user-a", "alpha", ALL)
    bravo = browser_issue(c, passwords, "user-b", "bravo", {READ, PROJECT_READ})
    with TestClient(build_server(store, issuer=ISSUER).streamable_http_app(), base_url=URL) as http:
        a = MCPClient(http, alpha).connect()
        b = MCPClient(http, bravo).connect()
        assert a.call("telaryn_whoami")["workspace"] == "alpha"
        assert b.call("telaryn_whoami")["workspace"] == "bravo"
        data = {"client_id": CLIENT_ID, "token": alpha, "token_type_hint": "access_token"}
        response = c.post("/revoke", base_url=ISSUER, data=data)
        assert response.status_code == 200
        assert a.request("tools/list", {}).status_code == 401
        assert b.call("telaryn_whoami")["user"] == "user-b"
        assert c.post("/revoke", base_url=ISSUER, data=data).status_code == 200
        assert c.post("/revoke", base_url=ISSUER, data={
            **data, "token": token_urlsafe(32)}).status_code == 200


def test_login_rejects_wrong_password_and_nonce(browser_env):
    store, app, passwords = browser_env
    c = app.test_client()
    _, query = params()
    assert login(c, query, "user-a", passwords["user-b"]).status_code == 401
    assert login(c, query, "user-a", passwords["user-a"], tamper=True).status_code == 400
    assert not store.grants


def test_browser_workspace_cannot_be_overridden(browser_env):
    store, app, passwords = browser_env
    c = app.test_client()
    _, query = params({READ, PROJECT_READ})
    response = login(c, query, "user-b", passwords["user-b"])
    page = c.get(response.headers["Location"], base_url=ISSUER)
    assert "<option>bravo</option>" in page.get_data(as_text=True)
    assert "<option>alpha</option>" not in page.get_data(as_text=True)
    assert approve(c, query, field(page, "consent_nonce"), "alpha").status_code == 403
    assert not store.grants


def test_revoke_rejects_unregistered_client(browser_env):
    store, app, passwords = browser_env
    c = app.test_client()
    raw = browser_issue(c, passwords, "user-a", "alpha", ALL)
    response = c.post("/revoke", base_url=ISSUER, data={
        "client_id": "unknown", "token": raw})
    assert response.status_code in (400, 401)
    with store.lock:
        assert store.validate(raw) is not None


@pytest.mark.parametrize("path", [
    "/callback?state=wrong&code=example",
    "/callback?state=expected&state=expected&code=example",
    "/callback?state=expected&code=example&error=access_denied",
    "/callback?state=expected&code=",
    "/other?state=expected&code=example",
])
def test_callback_rejects_invalid_input(path):
    with pytest.raises(ValueError):
        parse_callback(path, "expected")


def test_callback_accepts_valid_response_and_denial():
    assert parse_callback("/callback?state=expected&code=example", "expected") == "example"
    assert parse_callback("/callback?state=expected&error=access_denied", "expected") is None
