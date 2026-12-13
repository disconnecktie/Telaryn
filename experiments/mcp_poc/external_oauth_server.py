"""Local synthetic origin launcher. No tunnel creation or production access."""
import asyncio
from contextlib import suppress
import logging
import os
import re
from secrets import compare_digest, token_urlsafe
from time import monotonic

import uvicorn
from starlette.responses import JSONResponse

from auth_server import digest
from external_oauth_poc import ExternalConfig, build_external_simulation

EDGE_HEADER = b"x-telaryn-poc-edge"
PORT = 18769


def valid_secret(value):
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{43,256}", value or ""))


class LocalEdgeOrigin:
    """Authenticate a loopback edge before reconstructing a canonical HTTPS scope.

    This is an HTTP origin behind an explicitly configured TLS-terminating
    edge, not a public HTTP server. Loopback alone is not authentication.
    """

    def __init__(self, config, gate, store, edge_secret):
        if not valid_secret(edge_secret):
            raise ValueError("A random synthetic edge credential is required.")
        self.config = config
        self.gate = gate
        self.store = store
        self.edge_digest = digest(edge_secret)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            try:
                await self.gate(scope, receive, send)
            finally:
                with self.store.lock:
                    self.store.grants.clear()
            return
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        peer = scope.get("client")
        headers = scope.get("headers", [])
        values = [v for k, v in headers if k.lower() == EDGE_HEADER]
        hosts = [v for k, v in headers if k.lower() == b"host"]
        protocols = [v for k, v in headers if k.lower() == b"x-forwarded-proto"]
        if (not peer or peer[0] != "127.0.0.1" or scope.get("scheme") != "http"
                or len(values) != 1 or len(values[0]) > 256
                or not compare_digest(self.edge_digest, digest(values[0].decode("latin-1")))
                or protocols != [b"https"]
                or hosts != [self.config.host.encode("ascii")]):
            return await JSONResponse({"error": "edge_required"}, status_code=403,
                                      headers={"Cache-Control": "no-store"})(scope, receive, send)

        # Only the authenticated local edge is trusted to indicate TLS.
        # Never derive issuer, host, resource or peer from forwarding headers.
        clean = dict(scope, scheme="https", server=(self.config.host, 443),
                     headers=[(k, v) for k, v in headers
                              if k.lower() != EDGE_HEADER
                              and not k.lower().startswith((b"x-forwarded-", b"cf-"))
                              and k.lower() not in {b"forwarded", b"x-real-ip"}])
        await self.gate(clean, receive, send)


def load_config(env):
    """Consume experimental environment values; never print credentials."""
    if env.pop("TELARYN_POC_ENABLE_LOCAL_EDGE", "") != "1":
        raise ValueError("Explicit local-edge enablement is required.")
    issuer = env.pop("TELARYN_POC_ISSUER", "")
    client = env.pop("TELARYN_POC_CLIENT_ID", "")
    callback = env.pop("TELARYN_POC_CALLBACK", "")
    method = env.pop("TELARYN_POC_AUTH_METHOD", "")
    secret = env.pop("TELARYN_POC_CLIENT_SECRET", "")
    edge = env.pop("TELARYN_POC_EDGE_SECRET", "")
    if not valid_secret(edge) or (method != "none" and not valid_secret(secret)):
        raise ValueError("Random synthetic credentials are required.")
    if (method == "none" and secret) or (secret and secret == edge):
        raise ValueError("Client and edge credentials must be separate.")
    config = ExternalConfig(issuer, client, callback, method,
                            digest(secret) if secret else None)
    return config, edge


def build_origin(config, edge_secret, login_hashes, **limits):
    store, gate = build_external_simulation(config, login_hashes, **limits)
    return store, LocalEdgeOrigin(config, gate, store, edge_secret)


def server_config(app, *, port=PORT):
    return uvicorn.Config(app, host="127.0.0.1", port=port, workers=1,
                          loop="asyncio", http="h11", ws="none",
                          proxy_headers=False, access_log=False, server_header=False,
                          log_level="critical", timeout_keep_alive=3,
                          timeout_graceful_shutdown=5, limit_concurrency=32,
                          lifespan="on")


async def serve_bounded(server, deadline, *, sockets=None):
    """Stop accepting requests at deadline and shut down the origin."""
    task = asyncio.create_task(server.serve(sockets=sockets))
    try:
        timeout = max(0, deadline - monotonic())
        await asyncio.wait({task}, timeout=timeout)
        if not task.done():
            server.should_exit = True
        await task
    finally:
        if not task.done():
            server.should_exit = True
            with suppress(asyncio.CancelledError):
                await task


def main():
    try:
        config, edge = load_config(os.environ)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    for name in ("authlib", "mcp", "werkzeug", "a2wsgi"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    codes = {user: token_urlsafe(24) for user in ("user-a", "user-b")}
    store, origin = build_origin(config, edge, {
        user: digest(code) for user, code in codes.items()})
    del edge
    try:
        print("Synthetic origin only. No tunnel created or authorized.", flush=True)
        for user, code in codes.items():
            print(f"{user} temporary login code: {code}", flush=True)
        codes.clear()
        print(f"Local origin: 127.0.0.1:{PORT}; expires in 30 minutes.", flush=True)
        asyncio.run(serve_bounded(uvicorn.Server(server_config(origin)), origin.gate.deadline))
    finally:
        with store.lock:
            store.grants.clear()


if __name__ == "__main__":
    main()
