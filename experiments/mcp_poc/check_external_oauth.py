"""Explicit test-only HTTPS configuration and ingress regression cases."""
from dataclasses import replace
from secrets import token_urlsafe
from urllib.parse import parse_qs, urlsplit
import re

import pytest
from starlette.testclient import TestClient

from auth_server import ALL, PROJECT_READ, READ, WRITE, digest
from check_auth_mcp import Client as MCPClient, INIT
from check_oauth_poc import params
from external_oauth_poc import ExternalConfig, build_external_simulation

# Reserved test identifiers. No real callback or hostname is registered.
ISSUER = "https://synthetic.example.invalid/"
CALLBACK = "https://chatgpt.com/connector/oauth/synthetic-test-only"
ORIGIN = ISSUER.rstrip("/")
CLIENT = "external-synthetic-test"


def setup(method="none", **limits):
    password = {u: token_urlsafe(24) for u in ("user-a", "user-b")}
    secret = token_urlsafe(32) if method != "none" else None
    config = ExternalConfig(ISSUER, CLIENT, CALLBACK, method,
                            digest(secret) if secret else None)
    store, app = build_external_simulation(config, {
        u: digest(p) for u, p in password.items()}, **limits)
    return config, store, app, password, secret


def field(page, name):
    return re.search(r'name="' + name + r'" value="([^"]+)"', page.text).group(1)


def query_for(config, scopes):
    verifier, query = params(scopes)
    query.update(client_id=config.client_id, resource=config.resource,
                 redirect_uri=config.callback)
    return verifier, query


def login(http, config, password, user, query):
    response = http.get("/authorize", params=query)
    assert response.status_code == 303, response.text
    page = http.get(response.headers["location"])
    assert page.status_code == 200
    cookie = page.headers["set-cookie"].lower()
    assert "secure" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert "domain=" not in cookie
    result = http.post("/authorize/login", headers={"Origin": ORIGIN},
                       data={"nonce": field(page, "nonce"), "user": user,
                             "password": password[user]})
    assert result.status_code == 303, result.text
    page = http.get(result.headers["location"])
    assert page.status_code == 200, page.text
    return page


def approve(http, query, page, workspace):
    return http.post("/authorize", params=query, headers={"Origin": ORIGIN},
                     data={"consent_nonce": field(page, "consent_nonce"),
                           "workspace": workspace, "decision": "approve"})


def code_for(http, config, password, user, workspace, scopes):
    verifier, query = query_for(config, scopes)
    page = login(http, config, password, user, query)
    response = approve(http, query, page, workspace)
    assert response.status_code == 302, response.text
    uri = urlsplit(response.headers["location"])
    assert uri._replace(query="", fragment="").geturl() == CALLBACK
    data = parse_qs(uri.query)
    assert data["state"] == [query["state"]]
    return verifier, data["code"][0]


def credentials(config, secret):
    if config.auth_method == "client_secret_basic":
        return {}, (config.client_id, secret)
    if config.auth_method == "client_secret_post":
        return {"client_id": config.client_id, "client_secret": secret}, None
    return {"client_id": config.client_id}, None


def exchange(http, config, secret, verifier, code, **overrides):
    fields, auth = credentials(config, secret)
    data = {"grant_type": "authorization_code", "code": code,
            "redirect_uri": config.callback, "resource": config.resource,
            "code_verifier": verifier, **fields, **overrides}
    return http.post("/token", data=data, auth=auth)


def revoke(http, config, secret, token):
    fields, auth = credentials(config, secret)
    return http.post("/revoke", data={"token": token, **fields}, auth=auth)


@pytest.mark.parametrize("method", ["none", "client_secret_basic", "client_secret_post"])
def test_external_oauth_flow_and_metadata(method):
    config, store, app, passwords, secret = setup(method)
    with TestClient(app, base_url=ISSUER, follow_redirects=False) as http:
        meta = http.get("/.well-known/oauth-authorization-server").json()
        assert meta["issuer"] == ISSUER
        assert meta["token_endpoint_auth_methods_supported"] == [method]
        assert meta["code_challenge_methods_supported"] == ["S256"]
        assert "registration_endpoint" not in meta
        assert not meta.get("authorization_response_iss_parameter_supported")
        challenge = MCPClient(http, None).request("initialize", INIT)
        assert challenge.status_code == 401
        assert ISSUER + ".well-known/oauth-protected-resource/mcp" in challenge.headers["www-authenticate"]
        protected = http.get("/.well-known/oauth-protected-resource/mcp").json()
        assert protected["resource"] == config.resource
        assert protected["authorization_servers"] == [ISSUER]
        assert set(protected["scopes_supported"]) == ALL
        verifier, code = code_for(http, config, passwords, "user-a", "alpha", ALL)
        if secret:
            assert exchange(http, config, token_urlsafe(32), verifier, code).status_code in (400, 401)
        token = exchange(http, config, secret, verifier, code)
        assert token.status_code == 200, token.text
        raw = token.json()["access_token"]
        with store.lock:
            grant = store.validate(raw)
            assert grant.resource == config.resource and grant.client == CLIENT
        mcp = MCPClient(http, raw).connect()
        assert mcp.call("telaryn_whoami")["workspace"] == "alpha"
        tools = {t["name"]: t for t in mcp.rpc("tools/list", {})["tools"]}
        assert tools["telaryn_create_ticket"]["_meta"]["securitySchemes"] == [
            {"type": "oauth2", "scopes": [WRITE]}]
        assert all(t["_meta"]["securitySchemes"][0]["type"] == "oauth2" for t in tools.values())
        assert revoke(http, config, secret, raw).status_code == 200
        assert mcp.request("tools/list", {}).status_code == 401


def test_external_readonly_and_workspace_isolation():
    config, store, app, passwords, secret = setup()
    with TestClient(app, base_url=ISSUER, follow_redirects=False) as http:
        v, c = code_for(http, config, passwords, "user-a", "alpha", ALL)
        a = MCPClient(http, exchange(http, config, secret, v, c).json()["access_token"]).connect()
        v, c = code_for(http, config, passwords, "user-b", "bravo", {READ, PROJECT_READ})
        b = MCPClient(http, exchange(http, config, secret, v, c).json()["access_token"]).connect()
        assert b.call("telaryn_whoami")["workspace"] == "bravo"
        assert {t["title"] for t in b.call("telaryn_list_tickets")["tickets"]} == {
            "bravo ticket", "bravo archived ticket"}
        foreign = a.call("telaryn_get_ticket", {"reference": "TKT-001"})
        b.call("telaryn_get_ticket", {"reference": foreign["public_id"]}, error=True)
        b.call("telaryn_create_ticket", {"project_reference": "PRJ-001",
               "title": "synthetic", "idempotency_key": "denied"}, error=True)


@pytest.mark.parametrize("overrides", [
    {"issuer": "http://synthetic.example.invalid/"},
    {"issuer": "https://synthetic.example.invalid"},
    {"issuer": "https://synthetic.example.invalid:443/"},
    {"issuer": "https://synthetic.example.invalid/prefix/"},
    {"issuer": "https://127.0.0.1/"},
    {"callback": "https://chatgpt.com.evil.invalid/connector/oauth/test"},
    {"callback": CALLBACK + "?unexpected=1"},
    {"callback": "http://chatgpt.com/connector/oauth/test"},
    {"client_id": ""},
    {"auth_method": "client_secret_basic"},
    {"auth_method": "none", "secret_hash": "a" * 64},
])
def test_configuration_rejects_unsafe_values(overrides):
    with pytest.raises(ValueError):
        ExternalConfig(**({"issuer": ISSUER, "client_id": CLIENT, "callback": CALLBACK} | overrides))


@pytest.mark.parametrize("method,path,headers,content,status", [
    ("GET", "/unknown", {}, None, 404),
    ("GET", "/register", {}, None, 404),
    ("POST", "/.well-known/oauth-authorization-server", {}, None, 405),
    ("GET", "/.well-known/oauth-authorization-server", {"Host": "foreign.invalid"}, None, 421),
    ("GET", "/.well-known/oauth-authorization-server", {"Origin": "https://foreign.invalid"}, None, 403),
    ("POST", "/authorize/login", {"Content-Type": "application/x-www-form-urlencoded"}, b"", 403),
    ("POST", "/mcp", {"Content-Type": "text/plain"}, b"{}", 415),
    ("POST", "/mcp", {"Content-Type": "application/json"}, b"x" * 16385, 413),
    ("GET", "/mcp?token=invalid", {}, None, 400),
    ("GET", "/%6dcp", {}, None, 400),
])
def test_ingress_rejections(method, path, headers, content, status):
    _, _, app, _, _ = setup()
    with TestClient(app, base_url=ISSUER, follow_redirects=False) as http:
        response = http.request(method, path, headers=headers, content=content)
        assert response.status_code == status
        assert response.headers["cache-control"] == "no-store"


def test_ingress_rejects_plain_http_even_with_forwarded_proto():
    _, _, app, _, _ = setup()
    with TestClient(app, base_url=ISSUER.replace("https:", "http:")) as http:
        assert http.get("/.well-known/oauth-authorization-server",
                        headers={"X-Forwarded-Proto": "https"}).status_code == 421


def test_forwarded_headers_cannot_change_metadata():
    config, _, app, _, _ = setup()
    with TestClient(app, base_url=ISSUER) as http:
        response = http.get("/.well-known/oauth-authorization-server",
                            headers={"X-Forwarded-Host": "foreign.invalid",
                                     "X-Forwarded-Proto": "http"})
        assert response.status_code == 200
        assert response.json()["issuer"] == config.issuer


def test_ingress_rate_and_lifetime_limits():
    _, _, app, _, _ = setup(rate=2)
    with TestClient(app, base_url=ISSUER) as http:
        path = "/.well-known/oauth-authorization-server"
        assert http.get(path).status_code == 200
        assert http.get(path).status_code == 200
        assert http.get(path).status_code == 429
    _, _, expired, _, _ = setup(lifetime=0)
    with TestClient(expired, base_url=ISSUER) as http:
        assert http.get(path).status_code == 503


def test_consumed_login_cookie_cannot_issue_second_code():
    config, store, app, passwords, _ = setup()
    with TestClient(app, base_url=ISSUER, follow_redirects=False) as http:
        _, query = query_for(config, ALL)
        page = login(http, config, passwords, "user-a", query)
        cookie = http.cookies.get("telaryn_synthetic_oauth")
        assert approve(http, query, page, "alpha").status_code == 302
        http.cookies.clear()
        http.cookies.set("telaryn_synthetic_oauth", cookie)
        assert approve(http, query, page, "alpha").status_code == 401
        assert not store.grants


def test_chatgpt_locale_hint_full_readonly_flow():
    config, store, app, passwords, secret = setup()
    with TestClient(app, base_url=ISSUER, follow_redirects=False) as http:
        verifier, query = query_for(config, {READ, PROJECT_READ})
        query["ui_locales"] = "en-US en"
        page = login(http, config, passwords, "user-b", query)
        response = approve(http, query, page, "bravo")
        assert response.status_code == 302
        callback = urlsplit(response.headers["location"])
        assert callback._replace(query="", fragment="").geturl() == config.callback
        data = parse_qs(callback.query)
        assert data["state"] == [query["state"]]
        token = exchange(http, config, secret, verifier, data["code"][0])
        assert token.status_code == 200, token.text
        body = token.json()
        assert set(body["scope"].split()) == {READ, PROJECT_READ}
        assert body["resource"] == config.resource
        assert "ui_locales" not in body
        mcp = MCPClient(http, body["access_token"]).connect()
        assert mcp.call("telaryn_whoami")["workspace"] == "bravo"
        assert mcp.call("telaryn_get_ticket", {"reference": "TKT-001"})["title"] == "bravo ticket"
        mcp.call("telaryn_create_ticket", {
            "project_reference": "PRJ-001", "title": "synthetic",
            "idempotency_key": "locale-denied"}, error=True)


@pytest.mark.parametrize("extras", [
    [("ui_locales", "")],
    [("ui_locales", "en-US\ninvalid")],
    [("ui_locales", "en " * 43 + "en")],
    [("ui_locales", "en"), ("ui_locales", "fr")],
    [("ui_locales", "en"), ("workspace", "bravo")],
])
def test_chatgpt_locale_hint_rejects_invalid_or_unknown_fields(extras):
    config, store, app, _, _ = setup()
    with TestClient(app, base_url=ISSUER, follow_redirects=False) as http:
        _, query = query_for(config, ALL)
        response = http.get("/authorize", params=list(query.items()) + extras)
        assert response.status_code == 400
        assert response.json()["error"] == "invalid_request"
        assert "location" not in response.headers
        assert not store.grants


def test_chatgpt_locale_hint_does_not_replace_required_resource():
    config, store, app, _, _ = setup()
    with TestClient(app, base_url=ISSUER, follow_redirects=False) as http:
        _, query = query_for(config, ALL)
        query["ui_locales"] = "en-US"
        del query["resource"]
        response = http.get("/authorize", params=query)
        assert response.status_code == 400
        assert not store.grants


def test_chatgpt_locale_hint_remains_bound_to_login_and_consent():
    config, store, app, passwords, _ = setup()
    with TestClient(app, base_url=ISSUER, follow_redirects=False) as http:
        _, query = query_for(config, ALL)
        query["ui_locales"] = "en-US"
        page = login(http, config, passwords, "user-a", query)
        changed = dict(query, ui_locales="fr")
        response = approve(http, changed, page, "alpha")
        assert response.status_code == 401
        assert not store.grants


def test_external_initial_redirect_sets_scoped_lax_cookie():
    config, store, app, _, _ = setup()
    with TestClient(app, base_url=ISSUER, follow_redirects=False) as http:
        _, query = query_for(config, {READ, PROJECT_READ})
        response = http.get("/authorize", params=query,
                            headers={"Sec-Fetch-Site": "cross-site",
                                     "Sec-Fetch-Mode": "navigate"})
        assert response.status_code == 303
        assert response.headers["location"] == "/authorize/login"
        cookie = response.headers["set-cookie"].lower()
        assert "samesite=lax" in cookie
        assert "secure" in cookie and "httponly" in cookie
        assert "path=/authorize" in cookie and "domain=" not in cookie
        assert response.headers["cache-control"] == "no-store"
        # HTTPX does not implement browser SameSite enforcement. This checks
        # the emitted cookie and redirect/session contract, not browser policy.
        page = http.get(response.headers["location"])
        assert page.status_code == 200
        assert "Temporary login code" in page.text
        assert not store.grants


def test_external_login_without_session_is_rejected():
    config, store, app, _, _ = setup()
    with TestClient(app, base_url=ISSUER, follow_redirects=False) as http:
        response = http.get("/authorize/login")
        assert response.status_code == 400
        assert response.json()["error"] == "invalid_request"
        assert not store.grants


@pytest.mark.parametrize("origin", [None, "null", "https://foreign.invalid"])
def test_lax_cookie_does_not_allow_cross_origin_login(origin):
    config, store, app, passwords, _ = setup()
    with TestClient(app, base_url=ISSUER, follow_redirects=False) as http:
        _, query = query_for(config, {READ, PROJECT_READ})
        start = http.get("/authorize", params=query)
        page = http.get(start.headers["location"])
        headers = {"Origin": origin} if origin else {}
        response = http.post("/authorize/login", headers=headers,
                             data={"nonce": field(page, "nonce"), "user": "user-b",
                                   "password": passwords["user-b"]})
        assert response.status_code == 403
        assert not store.grants


@pytest.mark.parametrize("origin", [None, "null", "https://foreign.invalid"])
def test_lax_cookie_does_not_allow_cross_origin_consent(origin):
    config, store, app, passwords, _ = setup()
    with TestClient(app, base_url=ISSUER, follow_redirects=False) as http:
        _, query = query_for(config, {READ, PROJECT_READ})
        page = login(http, config, passwords, "user-b", query)
        headers = {"Origin": origin} if origin else {}
        response = http.post("/authorize", params=query, headers=headers,
                             data={"consent_nonce": field(page, "consent_nonce"),
                                   "workspace": "bravo", "decision": "approve"})
        assert response.status_code == 403
        assert not store.grants


def test_external_form_referrer_policy_is_narrow():
    config, store, app, passwords, secret = setup()
    with TestClient(app, base_url=ISSUER, follow_redirects=False) as http:
        verifier, query = query_for(config, {READ, PROJECT_READ})
        start = http.get("/authorize", params=query)
        assert start.status_code == 303
        assert start.headers.get_list("referrer-policy") == ["no-referrer"]
        login_page = http.get(start.headers["location"])
        assert login_page.status_code == 200
        assert login_page.headers.get_list("referrer-policy") == ["strict-origin"]
        assert login_page.headers["cache-control"] == "no-store"
        signed_in = http.post("/authorize/login", headers={"Origin": ORIGIN},
                              data={"nonce": field(login_page, "nonce"), "user": "user-b",
                                    "password": passwords["user-b"]})
        assert signed_in.status_code == 303
        assert signed_in.headers.get_list("referrer-policy") == ["no-referrer"]
        consent_page = http.get(signed_in.headers["location"])
        assert consent_page.status_code == 200
        assert consent_page.headers.get_list("referrer-policy") == ["strict-origin"]
        assert consent_page.headers["cache-control"] == "no-store"
        approved = approve(http, query, consent_page, "bravo")
        assert approved.status_code == 302
        assert approved.headers.get_list("referrer-policy") == ["no-referrer"]
        data = parse_qs(urlsplit(approved.headers["location"]).query)
        token = exchange(http, config, secret, verifier, data["code"][0])
        assert token.status_code == 200
        assert token.headers.get_list("referrer-policy") == ["no-referrer"]
        for path in ("/.well-known/oauth-authorization-server",
                     "/.well-known/oauth-protected-resource/mcp", "/mcp", "/unknown"):
            response = http.get(path)
            assert response.headers.get_list("referrer-policy") == ["no-referrer"]
        bad = http.get("/authorize")
        assert bad.status_code == 400
        assert bad.headers.get_list("referrer-policy") == ["no-referrer"]
        mcp = MCPClient(http, token.json()["access_token"]).connect()
        assert mcp.call("telaryn_whoami")["workspace"] == "bravo"


def test_external_flask_form_policy_matches_gate():
    from oauth_poc import build_authorization_app

    config, store, _, passwords, _ = setup()
    app = build_authorization_app(store, external=config,
                                  login_hashes={u: digest(p) for u, p in passwords.items()})
    with app.test_client() as client:
        _, query = query_for(config, {READ, PROJECT_READ})
        start = client.get("/authorize", base_url=ISSUER, query_string=query)
        assert start.status_code == 303
        assert start.headers.getlist("Referrer-Policy") == ["no-referrer"]
        page = client.get("/authorize/login", base_url=ISSUER)
        assert page.status_code == 200
        assert page.headers.getlist("Referrer-Policy") == ["strict-origin"]
        metadata = client.get("/.well-known/oauth-authorization-server", base_url=ISSUER)
        assert metadata.headers.getlist("Referrer-Policy") == ["no-referrer"]
