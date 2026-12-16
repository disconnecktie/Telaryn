"""The standalone fixture admits only reviewed paths, not normal app APIs."""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse

from app.api.mcp_fixture_ingress import FixtureIngress
from app.mcp_external_fixture import validate_fixture, OWNER_EMAIL, COOKIE_NAME

HOST = "mcp-test.example.test"
ISSUER = "https://" + HOST
HEADERS = {"Host": HOST, "X-Forwarded-Proto": "https"}
LOGIN = {"email": OWNER_EMAIL, "password": "synthetic-test-password"}
DB_PASSWORD = "a" * 48


@pytest.fixture
def ingress():
    seen = []

    async def upstream(scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        seen.append(scope)
        await JSONResponse({"scheme": scope["scheme"], "path": scope["path"]},
                           headers={"Cache-Control": "public"})(scope, receive, send)

    wrapper = FixtureIngress(upstream, host=HOST, clock=lambda: 0.0)
    with TestClient(wrapper, base_url="http://localhost") as client:
        yield client, seen


@pytest.mark.parametrize("path,method", [
    ("/", "GET"), ("/api/mcp", "POST"), ("/api/projects", "GET"),
    ("/projects", "GET"), ("/dev/reload-settings", "POST"),
    ("/docs", "GET"), ("/mcp/", "POST"), ("/mcp-oauth/token", "GET"),
    ("/mcp-oauth/unreviewed", "POST"), ("/auth/login", "GET"),
    ("/%6dcp", "POST"),
])
def test_unreviewed_routes_do_not_reach_application(ingress, path, method):
    client, seen = ingress
    response = client.request(method, path, headers=HEADERS)
    assert response.status_code == 404
    assert response.headers["cache-control"] == "no-store"
    assert not seen


@pytest.mark.parametrize("headers", [
    {"Host": "other.example.test", "X-Forwarded-Proto": "https"},
    {"Host": HOST},
    {"Host": HOST, "X-Forwarded-Proto": "http"},
    [("Host", HOST), ("Host", HOST), ("X-Forwarded-Proto", "https")],
    [("Host", HOST), ("X-Forwarded-Proto", "https"), ("X-Forwarded-Proto", "http")],
])
def test_rejects_wrong_host_and_ambiguous_proxy_scheme(ingress, headers):
    client, seen = ingress
    assert client.get("/.well-known/oauth-authorization-server", headers=headers).status_code == 404
    assert not seen


def test_scheme_fixed_and_forwarded_identity_removed(ingress):
    client, seen = ingress
    response = client.post("/mcp", headers=HEADERS | {
        "X-Forwarded-For": "synthetic", "X-Real-IP": "synthetic",
        "Forwarded": "synthetic", "CF-Connecting-IP": "synthetic",
        "Authorization": "Bearer synthetic",
    })
    assert response.json() == {"scheme": "https", "path": "/mcp"}
    assert response.headers["cache-control"] == "no-store"
    headers = dict(seen[0]["headers"])
    assert headers[b"authorization"] == b"Bearer synthetic"
    assert not set(headers) & {b"x-forwarded-for", b"x-forwarded-proto",
                               b"x-real-ip", b"forwarded", b"cf-connecting-ip"}


@pytest.mark.parametrize("path", ["/mcp?test=1", "/mcp-oauth/token?test=1"])
def test_no_query_on_non_authorization_routes(ingress, path):
    client, seen = ingress
    assert client.post(path, headers=HEADERS).status_code == 400
    assert not seen


def test_login_rate_and_oauth_independent_resource_capacity(ingress):
    client, seen = ingress
    for _ in range(3):
        assert client.post("/auth/login", headers=HEADERS, json=LOGIN).status_code == 200
    response = client.post("/auth/login", headers=HEADERS, json=LOGIN)
    assert response.status_code == 429 and response.headers["retry-after"] == "10"
    assert len(seen) == 3
    # Distinct budget for resources, even when OAuth requests are throttled.
    assert client.post("/mcp", headers=HEADERS).status_code == 200


def test_oauth_global_rate_limit(ingress):
    client, seen = ingress
    for _ in range(12):
        assert client.get("/.well-known/oauth-authorization-server", headers=HEADERS).status_code == 200
    assert client.get("/.well-known/oauth-authorization-server", headers=HEADERS).status_code == 429
    assert len(seen) == 12
    assert client.post("/mcp", headers=HEADERS).status_code == 200


def test_oversized_oauth_body_rejected_before_application(ingress):
    client, seen = ingress
    response = client.post("/mcp-oauth/token", headers=HEADERS, content=b"x" * 8193)
    assert response.status_code == 413
    assert not seen


def test_invalid_login_never_reflects_password(ingress):
    client, seen = ingress
    response = client.post("/auth/login", headers=HEADERS, json={
        "email": "not-an-email", "password": "synthetic-sensitive-value",
    })
    assert response.status_code == 400
    assert "synthetic-sensitive-value" not in response.text
    assert not seen


def configuration():
    return SimpleNamespace(
        database_url=f"postgresql+psycopg://mcp_fixture:{DB_PASSWORD}@mcp-fixture-db:5432/mcp_fixture",
        environment="development", bootstrap_user_email=OWNER_EMAIL, ai_provider="none",
        openai_api_key=None, session_cookie_secure=True, session_cookie_name=COOKIE_NAME,
        frontend_origins=ISSUER, mcp_oauth_issuer=ISSUER,
        mcp_oauth_redirect_uri="https://chatgpt.com/connector/oauth/synthetic-fixture",
        mcp_oauth_dev_enabled=True, mcp_transport_dev_enabled=True,
        mcp_audit_retention_dev_enabled=False, access_request_intake_enabled=False,
    )


def test_fixture_configuration_is_explicit_and_isolated():
    validate_fixture(configuration(), {"MCP_FIXTURE_APPROVED": "yes", "MCP_FIXTURE_DB_PASSWORD": DB_PASSWORD})


@pytest.mark.parametrize("name,value", [
    ("database_url", "sqlite:///atlas.db"),
    ("database_url", f"postgresql+psycopg://mcp_fixture:{DB_PASSWORD}@production.example.test:5432/mcp_fixture"),
    ("environment", "production"),
    ("ai_provider", "openai"),
    ("openai_api_key", "synthetic"),
    ("mcp_oauth_issuer", "https://telaryn.app"),
    ("mcp_oauth_redirect_uri", "https://chatgpt.com/connector_platform_oauth_redirect"),
    ("session_cookie_secure", False),
    ("session_cookie_name", "atlas_session"),
    ("mcp_transport_dev_enabled", False),
    ("mcp_audit_retention_dev_enabled", True),
])
def test_fixture_configuration_fails_closed(name, value):
    config = configuration()
    setattr(config, name, value)
    with pytest.raises(RuntimeError):
        validate_fixture(config, {"MCP_FIXTURE_APPROVED": "yes", "MCP_FIXTURE_DB_PASSWORD": DB_PASSWORD})


def test_fixture_requires_explicit_approval():
    with pytest.raises(RuntimeError):
        validate_fixture(configuration(), {"MCP_FIXTURE_DB_PASSWORD": DB_PASSWORD})
