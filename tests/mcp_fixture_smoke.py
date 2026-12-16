"""Exercise the actual isolated fixture through its loopback port.

CI synthetic callback only. Never follows redirects or sends traffic to ChatGPT.
Do not point at an existing environment.
"""
import base64
from hashlib import sha256
from html.parser import HTMLParser
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
import os
import secrets
import time
from urllib.parse import parse_qs, urlencode, urlsplit

PORT = 18765
HOST = "mcp-test.example.test"
ISSUER = "https://" + HOST
CALLBACK = "https://chatgpt.com/connector/oauth/synthetic-ci"
CLIENT = "synthetic-fixture-ci"
OWNER = "mcp-fixture-owner@example.com"


def request(method, path, *, data=None, headers=None, expected=200):
    connection = HTTPConnection("127.0.0.1", PORT, timeout=20)
    try:
        connection.request(method, path, body=data, headers={
            "Host": HOST, "X-Forwarded-Proto": "https", **(headers or {}),
        })
        response = connection.getresponse()
        status, metadata, body = response.status, response.getheaders(), response.read()
    finally:
        connection.close()
    assert status == expected, (method, path.split("?")[0], status, expected)
    assert any(k.lower() == "cache-control" and v == "no-store" for k, v in metadata)
    return metadata, body


class Inputs(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.values = {}
        self.feed(body.decode())

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "input" and "name" in fields and "value" in fields:
            self.values[fields["name"]] = fields["value"]


def cookies(headers):
    cookie = SimpleCookie()
    for key, value in headers:
        if key.lower() == "set-cookie":
            cookie.load(value)
    return "; ".join(f"{key}={value.value}" for key, value in cookie.items())


def form(path, values, headers=None, expected=200):
    return request("POST", path, data=urlencode(values).encode(),
                   headers={"Content-Type": "application/x-www-form-urlencoded", **(headers or {})},
                   expected=expected)


def main():
    for _ in range(60):
        try:
            _, metadata = request("GET", "/.well-known/oauth-authorization-server")
            break
        except OSError:
            time.sleep(1)
    else:
        raise RuntimeError("Fixture did not become reachable.")
    assert json.loads(metadata)["issuer"] == ISSUER
    _, body = request("GET", "/.well-known/oauth-protected-resource/mcp")
    assert json.loads(body)["resource"] == ISSUER + "/mcp"
    request("GET", "/projects", expected=404)
    request("GET", "/.well-known/oauth-authorization-server",
            headers={"X-Forwarded-Proto": "http"}, expected=404)
    request("POST", "/mcp", expected=401)

    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(24)
    fields = {
        "response_type": "code", "client_id": CLIENT, "redirect_uri": CALLBACK,
        "resource": ISSUER + "/mcp", "scope": "projects:read tickets:read",
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
    }
    headers, body = request("GET", "/mcp-oauth/authorize?" + urlencode(fields))
    handoff = cookies(headers)
    handle = Inputs(body).values["handle"]
    headers, _ = request("POST", "/auth/login", data=json.dumps({
        "email": OWNER, "password": os.environ["MCP_CI_LOGIN_PASSWORD"],
    }).encode(), headers={"Content-Type": "application/json", "Origin": ISSUER, "Cookie": handoff})
    session = cookies(headers)
    browser = {"Origin": ISSUER, "Cookie": session + "; " + handoff}
    _, body = form("/mcp-oauth/resume", {"handle": handle}, browser)
    consent = Inputs(body).values
    headers, _ = form("/mcp-oauth/decision", {
        "handle": consent["handle"], "csrf": consent["csrf"],
        "decision": "approve", "workspace_id": consent["workspace_id"],
    }, browser, expected=303)
    redirect = next(v for k, v in headers if k.lower() == "location")
    parts = urlsplit(redirect)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == CALLBACK
    query = parse_qs(parts.query)
    assert query["state"] == [state]
    _, body = form("/mcp-oauth/token", {
        "grant_type": "authorization_code", "client_id": CLIENT,
        "redirect_uri": CALLBACK, "resource": ISSUER + "/mcp",
        "code": query["code"][0], "code_verifier": verifier,
    })
    token = json.loads(body)["access_token"]
    request_id = 0

    def rpc(method, params=None):
        nonlocal request_id
        request_id += 1
        message = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        _, data = request("POST", "/mcp", data=json.dumps(message).encode(), headers={
            "Authorization": "Bearer " + token, "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        })
        return json.loads(data)["result"]

    rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                       "clientInfo": {"name": "Synthetic CI", "version": "1"}})
    assert len(rpc("tools/list")["tools"]) == 11

    def call(name, arguments=None):
        result = rpc("tools/call", {"name": "telaryn_" + name, "arguments": arguments or {}})
        assert not result.get("isError"), name
        return result["structuredContent"]

    projects = call("list_projects")["projects"]
    assert [p["name"] for p in projects] == ["Synthetic MCP validation"]
    project = projects[0]["public_reference"]
    assert call("get_project", {"public_reference": project})["name"] == "Synthetic MCP validation"
    tickets = call("list_tickets")["tickets"]
    assert [t["title"] for t in tickets] == ["Validate the read-only connection"]
    ticket = tickets[0]["public_reference"]
    assert call("get_ticket", {"public_reference": ticket})["title"] == "Validate the read-only connection"
    args = {"ticket_reference": ticket}
    assert len(call("list_acceptance_criteria", args)["acceptance_criteria"]) == 1
    assert call("get_acceptance_criterion", args | {"public_reference": ticket + "-AC-001"})["text"]
    assert len(call("list_subtasks", args)["subtasks"]) == 1
    assert call("get_subtask", args | {"public_reference": ticket + "-ST-001"})["title"]
    for name in ("list_ticket_updates", "list_ticket_status_history", "list_ticket_activity_history"):
        assert len(call(name, args)["items"]) == 1
    form("/mcp-oauth/revoke", {"client_id": CLIENT, "token": token})
    request("POST", "/mcp", data=b"{}", headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }, expected=400)
    # Use a valid request envelope so revocation is checked rather than JSON shape.
    request("POST", "/mcp", data=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}',
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                     "Accept": "application/json, text/event-stream"}, expected=401)
    print("Isolated fixture OAuth, all eleven MCP reads, privacy filters and revocation passed.")


if __name__ == "__main__":
    main()
