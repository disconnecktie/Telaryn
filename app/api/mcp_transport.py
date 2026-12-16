"""Default-off MCP Streamable HTTP protocol boundary.

The official SDK owns JSON-RPC negotiation and the stateless transport.
Only explicitly registered Telaryn read tools are exposed; no prompts or resources.
"""
from contextlib import asynccontextmanager
from dataclasses import dataclass
import json
from urllib.parse import urlsplit

import anyio
from fastapi import HTTPException, Request
from mcp import types
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.version import SUPPORTED_PROTOCOL_VERSIONS
from pydantic import AnyHttpUrl, ValidationError
from starlette.concurrency import run_in_threadpool
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from app.api.mcp_oauth import _headers, _registration, configured_registration
from app.api.mcp_read_tools import AttributedAccessToken, TelarynReadMCP, TOOL_BY_NAME
from app.core.config import settings
from app.core.mcp_production_config import is_production_mcp_app, production_mcp_enabled
from app.db.session import SessionLocal
from app.services.mcp_authorization import MCPAccessDenied, READ_SCOPES
from app.services.mcp_grants import MCPBinding, TOKEN_PATTERN, verify_mcp_transport_attribution
from app.services.mcp_resource_limits import (
    GLOBAL_BURST, GLOBAL_PER_MINUTE, TokenBudget, mcp_session_factory,
)

RESOURCE_PATH = "/mcp"
METADATA_PATH = "/.well-known/oauth-protected-resource/mcp"
MAX_BODY = 16_384
MAX_CONCURRENT = 8
BODY_TIMEOUT_SECONDS = 10
# No resource reads or prompt retrieval. Only registered read tools are callable.
REQUEST_METHODS = frozenset({"initialize", "ping", "tools/list", "tools/call", "resources/list",
                             "resources/templates/list", "prompts/list"})


class MCPAuthenticationUnavailable(Exception):
    """Sanitized, retryable credential verification failure."""


class GrantVerifier:
    def __init__(self, binding: MCPBinding, session_factory):
        self.binding = binding
        self.session_factory = session_factory

    def _verify(self, token: str) -> AccessToken | None:
        if not TOKEN_PATTERN.fullmatch(token):
            return None
        try:
            with self.session_factory() as db:
                principal, grant_id = verify_mcp_transport_attribution(db, token=token, binding=self.binding)
        except MCPAccessDenied:
            return None
        except SQLAlchemyError:
            raise MCPAuthenticationUnavailable("Authentication temporarily unavailable.") from None
        return AttributedAccessToken(token=token, client_id=self.binding.client_id,
                                     scopes=sorted(principal.scopes), resource=self.binding.resource,
                                     subject_user_id=principal.user_id, workspace_id=principal.workspace_id,
                                     grant_id=grant_id)

    async def verify_token(self, token: str) -> AccessToken | None:
        # No database work on the event loop and no cached identity.
        return await run_in_threadpool(self._verify, token)


@dataclass
class TransportRuntime:
    binding: MCPBinding
    sdk_app: object
    limiter: anyio.CapacityLimiter
    request_budget: TokenBudget


def transport_enabled(app=None):
    if is_production_mcp_app(app):
        return production_mcp_enabled(app)
    return (settings.environment == "development" and settings.mcp_transport_dev_enabled
            and settings.mcp_oauth_dev_enabled)


@asynccontextmanager
async def mcp_transport_lifespan(app):
    app.state.mcp_transport = None
    if not transport_enabled(app):
        yield
        return
    try:
        binding = configured_registration(app).binding
    except HTTPException:
        yield
        return
    with mcp_session_factory(SessionLocal) as session_factory:
        server = TelarynReadMCP(
            "Telaryn", binding=binding, session_factory=session_factory, stateless_http=True, json_response=True, debug=False,
            log_level="WARNING", max_request_body_size=MAX_BODY,
            token_verifier=GrantVerifier(binding, session_factory),
            auth=AuthSettings(issuer_url=AnyHttpUrl(binding.issuer),
                              resource_server_url=AnyHttpUrl(binding.resource),
                              required_scopes=[], validate_token_resource=True),
            transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=[urlsplit(binding.issuer).netloc],
                allowed_origins=[binding.issuer],
            ),
        )
        sdk_app = server.streamable_http_app()
        async with server.session_manager.run():
            app.state.mcp_transport = TransportRuntime(
                binding, sdk_app, anyio.CapacityLimiter(MAX_CONCURRENT),
                TokenBudget(burst=GLOBAL_BURST, per_minute=GLOBAL_PER_MINUTE, max_keys=1),
            )
            try:
                yield
            finally:
                app.state.mcp_transport = None


def _failure(status, message):
    return JSONResponse({"detail": message}, status_code=status, headers=_headers())


def _unauthorized(binding):
    return JSONResponse(
        {"error": "invalid_token"}, status_code=401,
        headers={**_headers(), "WWW-Authenticate":
                 f'Bearer error="invalid_token", resource_metadata="{binding.issuer}{METADATA_PATH}"'},
    )


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key.")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("Invalid JSON constant.")


def _validate_message(body):
    # Prevalidate without echoing Pydantic/SDK input errors or arbitrary
    # request values. Let the SDK implement the actual protocol exchange.
    raw = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object,
                     parse_constant=_reject_constant)
    if (not isinstance(raw, dict) or set(raw) - {"jsonrpc", "id", "method", "params"}
            or raw.get("jsonrpc") != "2.0"):
        raise ValueError("Invalid envelope.")
    method = raw.get("method")
    if not isinstance(method, str):
        raise ValueError("Invalid method.")
    if method == "notifications/initialized":
        if "id" in raw:
            raise ValueError("Invalid notification.")
        types.JSONRPCNotification.model_validate(raw)
        types.ClientNotification.model_validate(raw)
    elif method in REQUEST_METHODS:
        if type(raw.get("id")) not in (int, str):
            raise ValueError("Invalid request identifier.")
        if method == "tools/call":
            params = raw.get("params")
            # Keep unknown names out of the SDK's tool-cache warning logs.
            # Do not allow task augmentation or arbitrary call parameters.
            if (type(params) is not dict or set(params) - {"name", "arguments", "_meta"}
                    or type(params.get("name")) is not str or params["name"] not in TOOL_BY_NAME
                    or ("arguments" in params and type(params["arguments"]) is not dict)):
                raise ValueError("Invalid tool call.")
        types.JSONRPCRequest.model_validate(raw)
        types.ClientRequest.model_validate(raw)
    else:
        raise ValueError("Method unavailable.")


async def _bounded_body(request):
    lengths = request.headers.getlist("content-length")
    if lengths:
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
            raise ValueError("Invalid length.")
        if len(lengths[0]) > 10 or int(lengths[0]) > MAX_BODY:
            raise OverflowError("Body too large.")
    body = bytearray()
    with anyio.fail_after(BODY_TIMEOUT_SECONDS):
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_BODY:
                raise OverflowError("Body too large.")
            body.extend(chunk)
    if lengths and int(lengths[0]) != len(body):
        raise ValueError("Invalid length.")
    return bytes(body)


class MCPResourceEndpoint:
    """ASGI adapter preserves exact /mcp (no mount redirect or cookie fallback)."""

    async def __call__(self, scope, receive, send):
        request = Request(scope, receive)
        runtime = getattr(scope["app"].state, "mcp_transport", None)
        try:
            if not transport_enabled(scope["app"]) or runtime is None:
                raise HTTPException(404)
            registration = _registration(request)
            if registration.binding != runtime.binding:
                raise HTTPException(404)
        except HTTPException:
            return await _failure(404, "Not found.")(scope, receive, send)

        # Bound all canonical resource requests before token parsing or DB work.
        # No per-token or untrusted-address state is allocated here.
        retry = runtime.request_budget.admit(0)
        if retry:
            return await JSONResponse(
                {"detail": "Request rate exceeded."}, status_code=429,
                headers={**_headers(), "Retry-After": str(retry)},
            )(scope, receive, send)

        origins = request.headers.getlist("origin")
        if origins and origins != [runtime.binding.issuer]:
            return await _failure(403, "Request origin is not allowed.")(scope, receive, send)
        if request.url.query:
            return await _failure(400, "Invalid request.")(scope, receive, send)
        if request.url.path == METADATA_PATH:
            if request.method != "GET":
                return await Response(status_code=405, headers={**_headers(), "Allow": "GET"})(scope, receive, send)
            return await JSONResponse({
                "resource": runtime.binding.resource,
                "authorization_servers": [runtime.binding.issuer],
                "bearer_methods_supported": ["header"],
                "scopes_supported": sorted(READ_SCOPES),
            }, headers=_headers())(scope, receive, send)

        auth = request.headers.getlist("authorization")
        if (len(auth) != 1 or not auth[0].lower().startswith("bearer ")
                or not TOKEN_PATTERN.fullmatch(auth[0][7:])):
            return await _unauthorized(runtime.binding)(scope, receive, send)
        # Never accept a client-selected protocol session identifier.
        if request.headers.getlist("mcp-session-id"):
            return await _failure(400, "Transport is stateless.")(scope, receive, send)
        # A standalone GET stream or termination is intentionally unsupported.
        # Do not allow the SDK to open a long-lived stream in stateless mode.
        if request.method != "POST":
            return await Response(status_code=405, headers={**_headers(), "Allow": "POST"})(scope, receive, send)
        versions = request.headers.getlist("mcp-protocol-version")
        if versions and (len(versions) != 1 or versions[0] not in SUPPORTED_PROTOCOL_VERSIONS):
            return await _failure(400, "Unsupported protocol version.")(scope, receive, send)

        try:
            runtime.limiter.acquire_nowait()
        except anyio.WouldBlock:
            return await _failure(503, "Transport capacity reached.")(scope, receive, send)
        try:
            sdk_receive = receive
            if request.method == "POST":
                # Reject unsupported content encodings and duplicate headers.
                media = request.headers.getlist("content-type")
                if (len(media) != 1 or media[0].split(";", 1)[0].strip().lower() != "application/json"
                        or request.headers.getlist("content-encoding")):
                    return await _failure(415, "Unsupported content type.")(scope, receive, send)
                try:
                    body = await _bounded_body(request)
                    _validate_message(body)
                except OverflowError:
                    return await _failure(413, "Request too large.")(scope, receive, send)
                except TimeoutError:
                    return await _failure(408, "Request timed out.")(scope, receive, send)
                except (ValueError, UnicodeError, ValidationError, RecursionError):
                    return await _failure(400, "Invalid MCP request.")(scope, receive, send)

                delivered = False

                async def sdk_receive():
                    nonlocal delivered
                    if not delivered:
                        delivered = True
                        return {"type": "http.request", "body": body, "more_body": False}
                    return await receive()

            # Copy the ASGI scope because the SDK's Starlette app owns its
            # inner routing/authentication state. It verifies the grant anew.
            response_started = False
            sdk_server_error = False

            async def protected_send(message):
                nonlocal response_started, sdk_server_error
                if message["type"] == "http.response.start":
                    # Starlette's SDK error middleware sends a 500 before
                    # re-raising. Defer that response so we can translate a
                    # verification outage without emitting two HTTP responses.
                    if message["status"] == 500:
                        sdk_server_error = True
                        return
                    response_started = True
                    response_headers = MutableHeaders(scope=message)
                    for name, value in _headers().items():
                        response_headers[name] = value
                if not sdk_server_error:
                    await send(message)

            try:
                await runtime.sdk_app(dict(scope), sdk_receive, protected_send)
            except MCPAuthenticationUnavailable:
                if response_started:
                    raise
                return await JSONResponse(
                    {"detail": "Authentication temporarily unavailable."}, status_code=503,
                    headers={**_headers(), "Retry-After": "2"},
                )(scope, receive, send)
            if sdk_server_error:
                return await _failure(500, "MCP request failed.")(scope, receive, send)
        finally:
            runtime.limiter.release()


def install_mcp_transport(app):
    endpoint = MCPResourceEndpoint()
    app.router.routes.extend([
        Route(RESOURCE_PATH, endpoint=endpoint, include_in_schema=False),
        Route(METADATA_PATH, endpoint=endpoint, include_in_schema=False),
    ])
