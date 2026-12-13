"""HTTPS ingress simulation only. No listener, tunnel or production access."""
from dataclasses import dataclass, field
from collections import deque
from time import monotonic
from urllib.parse import urlsplit
import re
import asyncio

from a2wsgi import WSGIMiddleware
from starlette.responses import JSONResponse

from auth_server import ALL, Store, build_server
from oauth_poc import build_authorization_app


@dataclass(frozen=True)
class ExternalConfig:
    issuer: str
    client_id: str
    callback: str
    auth_method: str = "none"
    secret_hash: str | None = field(default=None, repr=False)

    def __post_init__(self):
        # Dedicated canonical HTTPS hostname; no credentials, port, query,
        # fragment or path prefix. Actual DNS ownership requires operator review.
        u = urlsplit(self.issuer)
        host = u.hostname or ""
        if (not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+", host)
                or not re.search(r"\.[a-z][a-z0-9-]*$", host)
                or host in {"localhost", "chatgpt.com"}
                or self.issuer != "https://" + host + "/"):
            raise ValueError("A canonical dedicated HTTPS issuer is required.")
        callback = urlsplit(self.callback)
        if (callback.scheme != "https" or callback.netloc != "chatgpt.com"
                or callback.query or callback.fragment
                or not re.fullmatch(r"/connector/oauth/[A-Za-z0-9_-]{1,200}", callback.path)
                or self.callback != "https://chatgpt.com" + callback.path):
            raise ValueError("Exact callback-ID-specific ChatGPT HTTPS URI required.")
        if not re.fullmatch(r"[A-Za-z0-9._~-]{1,128}", self.client_id):
            raise ValueError("Invalid registered client identifier.")
        if self.auth_method not in {"none", "client_secret_basic", "client_secret_post"}:
            raise ValueError("Unsupported client authentication method.")
        if self.auth_method == "none":
            if self.secret_hash is not None:
                raise ValueError("Public clients must not configure a secret.")
        elif not re.fullmatch(r"[0-9a-f]{64}", self.secret_hash or ""):
            raise ValueError("Confidential clients require a configured secret digest.")

    @property
    def host(self):
        return urlsplit(self.issuer).hostname

    @property
    def resource(self):
        return self.issuer + "mcp"


OAUTH_PATHS = {
    "/.well-known/oauth-authorization-server": {"GET"},
    "/authorize": {"GET", "POST"},
    "/authorize/login": {"GET", "POST"},
    "/token": {"POST"},
    "/revoke": {"POST"},
}
MCP_PATHS = {
    "/.well-known/oauth-protected-resource/mcp": {"GET"},
    "/mcp": {"GET", "POST", "DELETE"},
}
MAX_BODY = 16384


class HTTPSGate:
    """Fail-closed ASGI gate for simulated HTTPS; not a TLS terminator."""

    def __init__(self, config, oauth, mcp, *, rate=120, concurrency=8, lifetime=1800):
        self.config = config
        self.oauth = oauth
        self.mcp = mcp
        self.rate = rate
        self.concurrency = concurrency
        self.deadline = monotonic() + lifetime
        self.requests = deque()
        self.active = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self.mcp(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            return

        async def no_cache(message):
            if message["type"] == "http.response.start":
                # Mirror the narrow Flask form-document policy. Do not let
                # an upstream response choose arbitrary referrer disclosure.
                form_page = (scope.get("method") == "GET"
                             and scope.get("path") in {"/authorize", "/authorize/login"}
                             and message["status"] == 200
                             and any(k.lower() == b"content-type"
                                     and v.split(b";", 1)[0].strip().lower() == b"text/html"
                                     for k, v in message.get("headers", [])))
                forced = {
                    b"cache-control": b"no-store",
                    b"referrer-policy": b"strict-origin" if form_page else b"no-referrer",
                    b"x-content-type-options": b"nosniff",
                    b"strict-transport-security": b"max-age=300",
                }
                message = dict(message, headers=[
                    (k, v) for k, v in message.get("headers", [])
                    if k.lower() not in forced] + list(forced.items()))
            await send(message)

        async def reject(status, error):
            await JSONResponse({"error": error}, status_code=status)(scope, receive, no_cache)

        now = monotonic()
        if now >= self.deadline:
            return await reject(503, "experiment_expired")
        while self.requests and self.requests[0] <= now - 60:
            self.requests.popleft()
        if len(self.requests) >= self.rate or self.active >= self.concurrency:
            return await reject(429, "request_limit")
        self.requests.append(now)
        self.active += 1
        try:
            headers = {}
            for name, value in scope.get("headers", []):
                headers.setdefault(name.lower(), []).append(value)
            if sum(len(k) + len(v) for k, v in scope.get("headers", [])) > 8192:
                return await reject(431, "headers_too_large")
            if any(len(headers.get(k, [])) > 1 for k in
                   (b"host", b"origin", b"authorization", b"content-length",
                    b"content-type", b"cookie")):
                return await reject(400, "duplicate_header")
            if (scope.get("scheme") != "https"
                    or headers.get(b"host") != [self.config.host.encode("ascii")]):
                return await reject(421, "invalid_host_or_scheme")
            path = scope["path"]
            raw_path = scope.get("raw_path", path.encode())
            if raw_path != path.encode("utf-8"):
                return await reject(400, "noncanonical_path")
            allowed = OAUTH_PATHS.get(path) or MCP_PATHS.get(path)
            if not allowed:
                return await reject(404, "not_found")
            method = scope["method"]
            if method not in allowed:
                return await reject(405, "method_not_allowed")
            origin = headers.get(b"origin", [])
            expected = self.config.issuer.rstrip("/").encode("ascii")
            if origin and origin != [expected]:
                return await reject(403, "invalid_origin")
            if path.startswith("/authorize") and method == "POST" and origin != [expected]:
                return await reject(403, "invalid_origin")
            if (len(scope.get("query_string", b"")) > 2048
                    or (path not in {"/authorize"} and scope.get("query_string"))):
                return await reject(400, "invalid_query")
            declared = headers.get(b"content-length", [None])[0]
            if declared is not None:
                if not declared.isdigit():
                    return await reject(400, "invalid_length")
                if int(declared) > MAX_BODY:
                    return await reject(413, "body_too_large")
            if b"transfer-encoding" in headers or b"content-encoding" in headers:
                return await reject(400, "unsupported_encoding")
            body = bytearray()
            try:
                async with asyncio.timeout(5):
                    while True:
                        msg = await receive()
                        if msg["type"] != "http.request":
                            return
                        body.extend(msg.get("body", b""))
                        if len(body) > MAX_BODY:
                            return await reject(413, "body_too_large")
                        if not msg.get("more_body"):
                            break
            except TimeoutError:
                return await reject(408, "body_timeout")
            if declared is not None and int(declared) != len(body):
                return await reject(400, "invalid_length")
            if method != "POST" and body:
                return await reject(400, "unexpected_body")
            if method == "POST":
                content_type = headers.get(b"content-type", [b""])[0].split(b";", 1)[0].strip().lower()
                expected_type = (b"application/json" if path == "/mcp"
                                 else b"application/x-www-form-urlencoded")
                if content_type != expected_type:
                    return await reject(415, "unsupported_media_type")
            sent = False

            async def replay():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": bytes(body), "more_body": False}
                return await receive()

            # Never trust caller-supplied proxy headers or send cookies to MCP.
            clean = dict(scope, headers=[
                (k, v) for k, v in scope.get("headers", [])
                if not (k.lower().startswith((b"x-forwarded-", b"cf-"))
                        or k.lower() in {b"forwarded", b"x-real-ip"}
                        or (path in MCP_PATHS and k.lower() == b"cookie"))])
            if path == "/.well-known/oauth-protected-resource/mcp":
                return await JSONResponse({
                    "resource": self.config.resource,
                    "authorization_servers": [self.config.issuer],
                    "scopes_supported": sorted(ALL),
                })(clean, replay, no_cache)
            target = self.oauth if path in OAUTH_PATHS else self.mcp
            await target(clean, replay, no_cache)
        finally:
            self.active -= 1


def build_external_simulation(config, login_hashes, **limits):
    """TestClient only. No real network listener is included."""
    store = Store(resource=config.resource, client=config.client_id)
    oauth = build_authorization_app(store, login_hashes=login_hashes, external=config)
    mcp = build_server(store, issuer=config.issuer, external_host=config.host)
    app = HTTPSGate(config, WSGIMiddleware(oauth, workers=4),
                    mcp.streamable_http_app(), **limits)
    return store, app
