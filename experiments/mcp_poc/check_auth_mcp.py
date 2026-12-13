"""Explicit local protocol tests; run using the isolated MCP environment."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import count

import pytest
from starlette.testclient import TestClient

from auth_server import ALL, PROJECT_READ, READ, Store, build_server, store_from_environment

URL = "http://127.0.0.1:8766"
INIT = {"protocolVersion": "2025-03-26", "capabilities": {},
        "clientInfo": {"name": "synthetic-auth-test", "version": "0.1"}}


class Client:
    def __init__(self, http, token):
        self.http = http
        self.headers = {"Accept": "application/json, text/event-stream"}
        if token:
            self.headers["Authorization"] = "Bearer " + token
        self.ids = count(1)

    def request(self, method, params):
        return self.http.post("/mcp", headers=self.headers, json={
            "jsonrpc": "2.0", "id": next(self.ids), "method": method, "params": params})

    def rpc(self, method, params):
        response = self.request(method, params)
        assert response.status_code == 200
        payload = response.json()
        assert "error" not in payload, payload
        return payload["result"]

    def connect(self):
        result = self.rpc("initialize", INIT)
        self.headers["MCP-Protocol-Version"] = result["protocolVersion"]
        response = self.http.post("/mcp", headers=self.headers, json={
            "jsonrpc": "2.0", "method": "notifications/initialized"})
        assert response.is_success
        return self

    def call(self, name, arguments=None, *, error=False):
        result = self.rpc("tools/call", {"name": name, "arguments": arguments or {}})
        assert bool(result.get("isError", False)) == error, result
        if error:
            return result.get("content", [])
        assert "structuredContent" in result, result
        return result["structuredContent"]


@pytest.fixture
def env():
    store = Store()
    tokens = {
        "alpha": store.issue("user-a", "alpha"),
        "bravo": store.issue("user-a", "bravo"),
        "reader": store.issue("user-b", "bravo", scopes={READ, PROJECT_READ}),
        "role_reader": store.issue("user-b", "bravo", scopes=ALL),
        "limited": store.issue("user-a", "alpha", scopes={PROJECT_READ}),
    }
    with TestClient(build_server(store).streamable_http_app(), base_url=URL) as http:
        yield store, tokens, http


def client(env, name="alpha"):
    _, tokens, http = env
    return Client(http, tokens[name]).connect()


def test_missing_invalid_expired_wrong_resource_and_revoked(env):
    store, tokens, http = env
    expired = store.issue("user-a", "alpha", lifetime=-1)
    wrong_resource = store.issue("user-a", "alpha", resource="https://other.invalid/mcp")
    revoked = store.issue("user-a", "alpha")
    store.revoke(revoked)
    for token in (None, "invalid-synthetic-token", expired, wrong_resource, revoked):
        response = Client(http, token).request("initialize", INIT)
        assert response.status_code == 401
        assert "bearer" in response.headers.get("www-authenticate", "").lower()
    assert client(env).call("telaryn_whoami")["workspace"] == "alpha"


def test_tool_discovery_and_identity(env):
    a, b = client(env), client(env, "bravo")
    tools = {t["name"]: t for t in a.rpc("tools/list", {})["tools"]}
    assert set(tools) == {"telaryn_whoami", "telaryn_list_projects", "telaryn_list_tickets",
                          "telaryn_get_ticket", "telaryn_create_ticket", "telaryn_update_ticket"}
    for tool in tools.values():
        assert tool["outputSchema"]
        assert "workspace_id" not in tool["inputSchema"].get("properties", {})
        assert "user_id" not in tool["inputSchema"].get("properties", {})
    assert a.call("telaryn_whoami") == {"user": "user-a", "workspace": "alpha",
                                       "scopes": sorted(ALL)}
    assert b.call("telaryn_whoami")["workspace"] == "bravo"
    assert client(env, "reader").call("telaryn_whoami")["user"] == "user-b"


def test_overlapping_references_and_foreign_public_ids(env):
    a, b = client(env), client(env, "bravo")
    local = {"reference": "TKT-001"}
    alpha = a.call("telaryn_get_ticket", local)
    bravo = b.call("telaryn_get_ticket", local)
    assert alpha["title"] == "alpha ticket" and bravo["title"] == "bravo ticket"
    assert alpha["public_id"] != bravo["public_id"]
    assert a.call("telaryn_get_ticket", {"reference": alpha["public_id"]}) == alpha
    foreign = a.call("telaryn_get_ticket", {"reference": bravo["public_id"]}, error=True)
    absent = a.call("telaryn_get_ticket", {"reference": "not-a-ticket"}, error=True)
    assert foreign == absent
    for c, expected in ((a, "alpha"), (b, "bravo")):
        assert all(t["title"].startswith(expected) for t in c.call("telaryn_list_tickets")["tickets"])
        assert all(p["name"].startswith(expected) for p in c.call("telaryn_list_projects")["projects"])


def test_override_and_foreign_mutations_rejected(env):
    a, b = client(env), client(env, "bravo")
    before_a = a.call("telaryn_list_tickets")
    before_b = b.call("telaryn_list_tickets")
    foreign_ticket = b.call("telaryn_get_ticket", {"reference": "TKT-001"})
    foreign_project = b.call("telaryn_list_projects")["projects"][0]
    create = {"project_reference": "PRJ-001", "title": "synthetic new", "idempotency_key": "one"}
    update = {"reference": "TKT-001", "title": "synthetic change", "idempotency_key": "two"}
    a.call("telaryn_create_ticket", {**create, "project_reference": foreign_project["public_id"]}, error=True)
    a.call("telaryn_update_ticket", {**update, "reference": foreign_ticket["public_id"]}, error=True)
    a.call("telaryn_get_ticket", {"reference": "TKT-001", "workspace_id": "bravo"}, error=True)
    a.call("telaryn_create_ticket", {**create, "workspace_id": "bravo"}, error=True)
    a.call("telaryn_update_ticket", {**update, "user_id": "user-b"}, error=True)
    assert a.call("telaryn_list_tickets") == before_a
    assert b.call("telaryn_list_tickets") == before_b


def test_scope_and_current_role_enforced(env):
    store, _, _ = env
    before = client(env, "bravo").call("telaryn_list_tickets")
    create = {"project_reference": "PRJ-001", "title": "synthetic", "idempotency_key": "scope"}
    for name in ("reader", "role_reader", "limited"):
        client(env, name).call("telaryn_create_ticket", create, error=True)
    client(env, "limited").call("telaryn_list_tickets", error=True)
    assert client(env, "bravo").call("telaryn_list_tickets") == before
    a = client(env)
    with store.lock:
        store.members[("user-a", "alpha")] = "reader"
    a.call("telaryn_create_ticket", create, error=True)
    assert a.call("telaryn_get_ticket", {"reference": "TKT-001"})["title"] == "alpha ticket"


def test_private_and_archived_records(env):
    a = client(env)
    assert {t["reference"] for t in a.call("telaryn_list_tickets")["tickets"]} == {"TKT-001", "TKT-004"}
    assert {p["reference"] for p in a.call("telaryn_list_projects")["projects"]} == {"PRJ-001", "PRJ-003"}
    for ref in ("TKT-002", "TKT-003"):
        a.call("telaryn_get_ticket", {"reference": ref}, error=True)
        a.call("telaryn_update_ticket", {"reference": ref, "title": "synthetic", "idempotency_key": ref}, error=True)
    for ref in ("PRJ-002", "PRJ-003"):
        a.call("telaryn_create_ticket", {"project_reference": ref, "title": "synthetic", "idempotency_key": ref}, error=True)
    a.call("telaryn_update_ticket", {"reference": "TKT-004", "title": "synthetic", "idempotency_key": "archive"}, error=True)


def test_revocation_membership_and_account_changes(env):
    store, tokens, _ = env
    a, b, reader = client(env), client(env, "bravo"), client(env, "reader")
    store.revoke(tokens["alpha"])
    assert a.request("tools/list", {}).status_code == 401
    assert b.call("telaryn_whoami")["workspace"] == "bravo"
    with store.lock:
        del store.members[("user-a", "bravo")]
    assert b.request("tools/list", {}).status_code == 401
    with store.lock:
        store.users["user-b"] = False
    assert reader.request("tools/list", {}).status_code == 401


def test_idempotency_isolation_and_visibility_recheck(env):
    store, _, _ = env
    a, b = client(env), client(env, "bravo")
    args = {"project_reference": "PRJ-001", "title": "synthetic new", "idempotency_key": "same-key"}
    first = a.call("telaryn_create_ticket", args)
    repeat = a.call("telaryn_create_ticket", args)
    other = b.call("telaryn_create_ticket", args)
    assert first["replayed"] is False and repeat == {**first, "replayed": True}
    assert other["replayed"] is False and other["ticket"]["public_id"] != first["ticket"]["public_id"]
    assert other["ticket"]["reference"] == first["ticket"]["reference"]
    a.call("telaryn_create_ticket", {**args, "title": "different"}, error=True)
    update = {"reference": first["ticket"]["reference"], "title": "synthetic updated", "idempotency_key": "same-key"}
    changed = a.call("telaryn_update_ticket", update)
    assert a.call("telaryn_update_ticket", update) == {**changed, "replayed": True}
    assert b.call("telaryn_get_ticket", {"reference": other["ticket"]["reference"]})["title"] == args["title"]
    with store.lock:
        ref = first["ticket"]["reference"]
        store.tickets["alpha"][ref] = replace(store.tickets["alpha"][ref], visible=False)
    a.call("telaryn_create_ticket", args, error=True)
    a.call("telaryn_update_ticket", update, error=True)


def test_concurrent_retry_creates_once(env):
    a, b = client(env), client(env)
    args = {"project_reference": "PRJ-001", "title": "synthetic concurrent", "idempotency_key": "race"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda c: c.call("telaryn_create_ticket", args), (a, b)))
    assert sorted(r["replayed"] for r in results) == [False, True]
    assert results[0]["ticket"] == results[1]["ticket"]
    tickets = a.call("telaryn_list_tickets")["tickets"]
    assert sum(t["title"] == args["title"] for t in tickets) == 1


def test_manual_launcher_environment(monkeypatch):
    import os
    from secrets import token_urlsafe

    alpha, bravo = token_urlsafe(32), token_urlsafe(32)
    monkeypatch.setenv("TELARYN_POC_ALPHA_TOKEN", alpha)
    monkeypatch.setenv("TELARYN_POC_BRAVO_TOKEN", bravo)
    store = store_from_environment()
    assert "TELARYN_POC_ALPHA_TOKEN" not in os.environ
    assert "TELARYN_POC_BRAVO_TOKEN" not in os.environ
    with store.lock:
        a = store.validate(alpha)
        b = store.validate(bravo)
        assert (a.user, a.workspace, a.scopes) == ("user-a", "alpha", ALL)
        assert (b.user, b.workspace, b.scopes) == ("user-b", "bravo", {READ, PROJECT_READ})


@pytest.mark.parametrize("mode", ["missing", "short", "duplicate", "whitespace"])
def test_manual_launcher_rejects_invalid_environment(monkeypatch, mode):
    import os
    from secrets import token_urlsafe

    alpha, bravo = token_urlsafe(32), token_urlsafe(32)
    monkeypatch.setenv("TELARYN_POC_ALPHA_TOKEN", alpha)
    monkeypatch.setenv("TELARYN_POC_BRAVO_TOKEN", bravo)
    if mode == "missing":
        monkeypatch.delenv("TELARYN_POC_ALPHA_TOKEN")
    elif mode == "short":
        monkeypatch.setenv("TELARYN_POC_ALPHA_TOKEN", "short")
    elif mode == "duplicate":
        monkeypatch.setenv("TELARYN_POC_BRAVO_TOKEN", alpha)
    else:
        monkeypatch.setenv("TELARYN_POC_ALPHA_TOKEN", alpha + " ")
    with pytest.raises(ValueError, match="distinct random URL-safe"):
        store_from_environment()
    assert "TELARYN_POC_ALPHA_TOKEN" not in os.environ
    assert "TELARYN_POC_BRAVO_TOKEN" not in os.environ
