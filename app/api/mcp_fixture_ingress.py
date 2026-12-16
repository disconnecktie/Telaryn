"""Restricted ingress for dedicated MCP listeners, never the normal app.

The fixture listener is loopback-only; the production listener requires
a separately reviewed private origin accessible only from trusted ingress.
Canonical host/proto checks do not themselves authenticate the proxy.
Forwarding identity headers are discarded.
"""
import json

import anyio
from pydantic import ValidationError
from starlette.datastructures import MutableHeaders
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse

from app.schemas.auth import LoginRequest
from app.services.mcp_resource_limits import TokenBudget

OAUTH_ROUTES = {
    "/.well-known/oauth-authorization-server": frozenset({"GET"}),
    "/mcp-oauth/authorize": frozenset({"GET"}),
    "/mcp-oauth/resume": frozenset({"POST"}),
    "/mcp-oauth/decision": frozenset({"POST"}),
    "/mcp-oauth/token": frozenset({"POST"}),
    "/mcp-oauth/revoke": frozenset({"POST"}),
    "/auth/login": frozenset({"POST"}),
    "/auth/session": frozenset({"GET", "DELETE"}),
}
RESOURCE_ROUTES = {
    "/.well-known/oauth-protected-resource/mcp": frozenset({"GET"}),
    "/mcp": frozenset({"POST", "GET", "DELETE"}),
}
MAX_OAUTH_BODY = 8192
BODY_TIMEOUT = 10
MAX_OAUTH_CONCURRENT = 4


def failure(status, *, retry=None):
    headers = {"Cache-Control": "no-store", "Pragma": "no-cache",
               "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}
    if retry is not None:
        headers["Retry-After"] = str(retry)
    return JSONResponse({"detail": {
        400: "Invalid request.", 404: "Not found.", 408: "Request timed out.",
        413: "Request too large.", 429: "Request rate exceeded.",
        503: "Request capacity reached.",
    }[status]}, status_code=status, headers=headers)


class FixtureIngress:
    oauth_routes = OAUTH_ROUTES

    def __init__(self, app, *, host, clock=None):
        self.app = app
        self.host = host.encode("ascii")
        options = {"clock": clock} if clock is not None else {}
        self.oauth = TokenBudget(burst=12, per_minute=30, max_keys=1, **options)
        self.login = TokenBudget(burst=3, per_minute=6, max_keys=1, **options)
        self.capacity = anyio.CapacityLimiter(MAX_OAUTH_CONCURRENT)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] != "http":
            return
        headers = scope["headers"]
        values = lambda name: [value for key, value in headers if key == name]
        path, method = scope["path"], scope["method"]
        routes = self.oauth_routes | RESOURCE_ROUTES
        if (values(b"host") != [self.host]
                or values(b"x-forwarded-proto") != [b"https"]
                or path not in routes or method not in routes[path]
                or scope.get("raw_path") != path.encode("ascii")):
            return await failure(404)(scope, receive, send)
        if (path != "/mcp-oauth/authorize" and scope.get("query_string")
                or len(scope.get("query_string", b"")) > 4096
                or values(b"content-encoding")):
            return await failure(400)(scope, receive, send)

        # Do not use any client-supplied forwarding/IP information for auth
        # or rate-limit identities. Scheme is fixed only at this isolated port.
        forwarded = dict(scope, scheme="https", headers=[
            (key, value) for key, value in headers
            if not (key == b"forwarded" or key == b"x-real-ip"
                    or key.startswith((b"x-forwarded-", b"cf-")))
        ])

        async def protected_send(message):
            if message["type"] == "http.response.start":
                response_headers = MutableHeaders(scope=message)
                response_headers["Cache-Control"] = "no-store"
                response_headers["Pragma"] = "no-cache"
                response_headers.setdefault("Referrer-Policy", "no-referrer")
                response_headers.setdefault("X-Content-Type-Options", "nosniff")
            await send(message)

        # Resource traffic already has independent body, admission, database
        # and tool limits. Keep OAuth/login traffic independently bounded.
        if path in RESOURCE_ROUTES:
            return await self.app(forwarded, receive, protected_send)
        retry = self.oauth.admit(0)
        if not retry and path == "/auth/login":
            retry = self.login.admit(0)
        if retry:
            return await failure(429, retry=retry)(scope, receive, send)
        try:
            self.capacity.acquire_nowait()
        except anyio.WouldBlock:
            return await failure(503, retry=2)(scope, receive, send)
        try:
            request = Request(scope, receive)
            lengths = values(b"content-length")
            if lengths and (len(lengths) != 1 or not lengths[0].isdigit()
                            or len(lengths[0]) > 10):
                return await failure(400)(scope, receive, send)
            if lengths and int(lengths[0]) > MAX_OAUTH_BODY:
                return await failure(413)(scope, receive, send)
            body = bytearray()
            try:
                with anyio.fail_after(BODY_TIMEOUT):
                    async for chunk in request.stream():
                        if len(body) + len(chunk) > MAX_OAUTH_BODY:
                            return await failure(413)(scope, receive, send)
                        body.extend(chunk)
            except TimeoutError:
                return await failure(408)(scope, receive, send)
            except ClientDisconnect:
                return
            if lengths and int(lengths[0]) != len(body):
                return await failure(400)(scope, receive, send)
            if method != "POST" and body:
                return await failure(400)(scope, receive, send)
            if path == "/auth/login":
                # Do not let default validation errors reflect submitted
                # passwords or unexpected fields to the browser.
                if values(b"content-type") != [b"application/json"]:
                    return await failure(400)(scope, receive, send)
                try:
                    payload = json.loads(body)
                    if (type(payload) is not dict or set(payload) != {"email", "password"}
                            or any(type(value) is not str for value in payload.values())):
                        raise ValueError()
                    LoginRequest.model_validate(payload)
                except (ValueError, UnicodeError, ValidationError, RecursionError):
                    return await failure(400)(scope, receive, send)
            delivered = False

            async def replay():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": bytes(body), "more_body": False}
                return await receive()

            await self.app(forwarded, replay, protected_send)
        finally:
            self.capacity.release()


class ProductionIngress(FixtureIngress):
    """Reuse reviewed bounds on a private, dedicated production listener."""
    oauth_routes = {path: methods for path, methods in OAUTH_ROUTES.items()
                    if path != "/auth/session"}
