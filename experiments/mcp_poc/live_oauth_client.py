"""Independent browser OAuth client; no token persistence or credential output."""
import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
from secrets import compare_digest, token_urlsafe
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit
import webbrowser

import httpx
from authlib.oauth2.rfc7636 import create_s256_code_challenge

from auth_server import ALL, PROJECT_READ, READ, RESOURCE
from oauth_poc import CALLBACK, CLIENT_ID, ISSUER


def parse_callback(path, expected_state):
    uri = urlsplit(path)
    if uri.path != "/callback" or uri.netloc or uri.scheme or uri.fragment:
        raise ValueError("Unexpected callback.")
    params = parse_qs(uri.query, keep_blank_values=True)
    if (set(params) not in ({"state", "code"}, {"state", "error"},
                           {"state", "error", "error_description"})
            or any(len(values) != 1 for values in params.values())
            or not compare_digest(params["state"][0].encode(), expected_state.encode())):
        raise ValueError("Invalid callback state or parameters.")
    if "error" in params:
        return None
    if not params["code"][0]:
        raise ValueError("Missing authorization code.")
    return params["code"][0]


def browser_code(scopes):
    verifier = token_urlsafe(48)
    state = token_urlsafe(32)
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.headers.get("Host") != "127.0.0.1:8768":
                self.send_error(400, "Unexpected host.")
                return
            try:
                code = parse_callback(self.path, state)
            except ValueError:
                self.send_error(400, "Invalid callback.")
                return
            result["code"] = code
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'")
            self.end_headers()
            self.wfile.write(b"Authorization response received. Return to the terminal.")

    query = {"response_type": "code", "client_id": CLIENT_ID,
             "redirect_uri": CALLBACK, "scope": " ".join(sorted(scopes)),
             "state": state, "code_challenge": create_s256_code_challenge(verifier),
             "code_challenge_method": "S256", "resource": RESOURCE}
    url = ISSUER + "authorize?" + urlencode(query)
    with HTTPServer(("127.0.0.1", 8768), Handler) as callback:
        callback.timeout = 1
        print("Opening the local authorization page. Select the requested synthetic identity.")
        if not webbrowser.open(url):
            print("Open this local URL in your browser:", url)
        deadline = monotonic() + 180
        while "code" not in result and monotonic() < deadline:
            callback.handle_request()
    if not result.get("code"):
        raise RuntimeError("Authorization declined or callback not received.")
    return result["code"], verifier


def verify(http, raw, user, workspace, scopes, write):
    headers = {"Authorization": "Bearer " + raw, "Accept": "application/json, text/event-stream"}
    serial = 0

    def rpc(method, params, notification=False):
        nonlocal serial
        serial += 1
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            payload["id"] = serial
        response = http.post(RESOURCE, headers=headers, json=payload)
        response.raise_for_status()
        if notification:
            return None
        return response.json()["result"]

    def tool(name, arguments=None, error=False):
        result = rpc("tools/call", {"name": name, "arguments": arguments or {}})
        if bool(result.get("isError")) != error:
            raise RuntimeError("Unexpected tool result: " + name)
        if error:
            if not any("Insufficient permission" in item.get("text", "")
                       for item in result.get("content", [])):
                raise RuntimeError("Write was rejected for an unexpected reason.")
            return None
        return result["structuredContent"]

    init = rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                               "clientInfo": {"name": "local-oauth-client", "version": "1"}})
    headers["MCP-Protocol-Version"] = init["protocolVersion"]
    rpc("notifications/initialized", {}, notification=True)
    names = {item["name"] for item in rpc("tools/list", {})["tools"]}
    if not {"telaryn_whoami", "telaryn_list_tickets", "telaryn_create_ticket"} <= names:
        raise RuntimeError("Required tools missing.")
    identity = tool("telaryn_whoami")
    if identity != {"user": user, "workspace": workspace, "scopes": sorted(scopes)}:
        raise RuntimeError("Unexpected authorized identity or scopes.")
    tickets = tool("telaryn_list_tickets")["tickets"]
    if (not any(t["title"] == workspace + " ticket" for t in tickets)
            or any(t["reference"] in {"TKT-002", "TKT-003"} or
                   t["title"].startswith(("alpha " if workspace == "bravo" else "bravo "))
                   for t in tickets)):
        raise RuntimeError("Unexpected ticket visibility.")
    print("PASS: authenticated identity, tool discovery and workspace ticket isolation.")
    args = {"project_reference": "PRJ-001", "title": "Local OAuth synthetic test",
            "idempotency_key": token_urlsafe(24)}
    first = tool("telaryn_create_ticket", args, error=not write)
    if write:
        second = tool("telaryn_create_ticket", args)
        if first["replayed"] or not second["replayed"] or first["ticket"] != second["ticket"]:
            raise RuntimeError("Synthetic mutation replay mismatch.")
        print("PASS: authorized synthetic creation and idempotent retry.")
    else:
        print("PASS: read-only mutation rejected.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", choices=["user-a", "user-b"], required=True)
    parser.add_argument("--workspace", choices=["alpha", "bravo"], required=True)
    parser.add_argument("--write", action="store_true", help="Explicitly test synthetic writes")
    args = parser.parse_args()
    if args.user == "user-b" and (args.workspace != "bravo" or args.write):
        parser.error("user-b has read-only Bravo membership.")
    scopes = ALL if args.write else {READ, PROJECT_READ}
    with httpx.Client(timeout=10, trust_env=False, follow_redirects=False) as http:
        metadata = http.get(ISSUER + ".well-known/oauth-authorization-server")
        metadata.raise_for_status()
        if metadata.json()["issuer"] != ISSUER:
            raise RuntimeError("Unexpected authorization server issuer.")
        code, verifier = browser_code(scopes)
        response = http.post(ISSUER + "token", data={
            "grant_type": "authorization_code", "client_id": CLIENT_ID,
            "code": code, "redirect_uri": CALLBACK, "code_verifier": verifier,
            "resource": RESOURCE})
        response.raise_for_status()
        token = response.json()
        raw = token["access_token"]
        try:
            if (token["resource"] != RESOURCE or token["token_type"].lower() != "bearer"
                    or set(token["scope"].split()) != set(scopes)):
                raise RuntimeError("Unexpected OAuth token metadata.")
            verify(http, raw, args.user, args.workspace, scopes, args.write)
        finally:
            revoked = http.post(ISSUER + "revoke", data={
                "client_id": CLIENT_ID, "token": raw, "token_type_hint": "access_token"})
            revoked.raise_for_status()
        denied = http.post(RESOURCE, headers={
            "Authorization": "Bearer " + raw, "Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        if denied.status_code != 401:
            raise RuntimeError("Revoked access token was not rejected.")
        print("PASS: OAuth revocation and subsequent MCP rejection.")


if __name__ == "__main__":
    main()
