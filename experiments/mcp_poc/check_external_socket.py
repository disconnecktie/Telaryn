"""Real loopback socket verification for the synthetic TLS-edge origin."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from secrets import token_urlsafe
import socket
from threading import Thread
from time import monotonic, sleep

import httpx
import pytest
import uvicorn

from auth_server import ALL, PROJECT_READ, READ, digest
from check_auth_mcp import Client as MCPClient, INIT
from check_external_oauth import ISSUER, CLIENT, CALLBACK, code_for, exchange, revoke
from external_oauth_poc import ExternalConfig
from external_oauth_server import (
    build_origin, load_config, server_config, serve_bounded,
)


METADATA = "/.well-known/oauth-authorization-server"


def env_for(edge, method="none", secret=""):
    return {
        "TELARYN_POC_ENABLE_LOCAL_EDGE": "1",
        "TELARYN_POC_ISSUER": ISSUER,
        "TELARYN_POC_CLIENT_ID": CLIENT,
        "TELARYN_POC_CALLBACK": CALLBACK,
        "TELARYN_POC_AUTH_METHOD": method,
        "TELARYN_POC_CLIENT_SECRET": secret,
        "TELARYN_POC_EDGE_SECRET": edge,
    }


def test_runtime_config_consumes_credentials():
    edge, secret = token_urlsafe(32), token_urlsafe(32)
    env = env_for(edge, "client_secret_post", secret)
    config, actual_edge = load_config(env)
    assert not env
    assert actual_edge == edge
    assert config.secret_hash == digest(secret)
    assert secret not in repr(config)


@pytest.mark.parametrize("change", [
    {"TELARYN_POC_ENABLE_LOCAL_EDGE": ""},
    {"TELARYN_POC_EDGE_SECRET": "short"},
    {"TELARYN_POC_AUTH_METHOD": "client_secret_basic"},
    {"TELARYN_POC_CLIENT_SECRET": "unexpected"},
    {"TELARYN_POC_CALLBACK": "https://foreign.invalid/callback"},
    {"TELARYN_POC_ISSUER": "http://synthetic.example.invalid/"},
])
def test_runtime_config_rejects_bad_values(change):
    env = env_for(token_urlsafe(32))
    env.update(change)
    with pytest.raises(ValueError):
        load_config(env)


def test_runtime_config_rejects_reused_secret():
    edge = token_urlsafe(32)
    with pytest.raises(ValueError):
        load_config(env_for(edge, "client_secret_basic", edge))


class EdgeTransport(httpx.BaseTransport):
    """Test edge: connect to real local HTTP while retaining logical HTTPS URL.

    No real TLS or external DNS is used. Do not use this adapter outside tests.
    """

    def __init__(self, port, edge):
        self.port = port
        self.edge = edge
        self.transport = httpx.HTTPTransport(trust_env=False)

    def handle_request(self, request):
        assert request.url.scheme == "https"
        assert request.url.host == "synthetic.example.invalid"
        headers = httpx.Headers(request.headers)
        headers["X-Telaryn-Poc-Edge"] = self.edge
        headers["X-Forwarded-Proto"] = "https"
        local = httpx.Request(
            request.method,
            request.url.copy_with(scheme="http", host="127.0.0.1", port=self.port),
            headers=headers, content=request.read(), extensions=request.extensions,
        )
        return self.transport.handle_request(local)

    def close(self):
        self.transport.close()


@contextmanager
def running(*, lifetime=30, concurrency=8, rate=120):
    passwords = {u: token_urlsafe(24) for u in ("user-a", "user-b")}
    edge = token_urlsafe(32)
    config = ExternalConfig(ISSUER, CLIENT, CALLBACK)
    store, origin = build_origin(config, edge, {
        u: digest(p) for u, p in passwords.items()},
        lifetime=lifetime, concurrency=concurrency, rate=rate)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(server_config(origin, port=port))
    errors = []

    def run():
        try:
            asyncio.run(serve_bounded(server, origin.gate.deadline, sockets=[sock]))
        except BaseException as exc:
            errors.append(exc)

    thread = Thread(target=run, daemon=True)
    thread.start()
    try:
        until = monotonic() + 5
        while not server.started and thread.is_alive() and monotonic() < until:
            sleep(0.01)
        assert server.started and not errors
        with httpx.Client(base_url=ISSUER, transport=EdgeTransport(port, edge),
                          follow_redirects=False, timeout=10) as http:
            yield config, store, origin, port, edge, passwords, server, thread, http
    finally:
        server.should_exit = True
        thread.join(timeout=8)
        sock.close()
        assert not thread.is_alive()
        assert not errors


def test_real_socket_oauth_isolation_revocation_and_shutdown():
    with running() as (config, store, origin, port, edge, passwords, server, thread, http):
        assert http.get(METADATA).json()["issuer"] == ISSUER
        assert MCPClient(http, None).request("initialize", INIT).status_code == 401
        v, c = code_for(http, config, passwords, "user-a", "alpha", ALL)
        raw = exchange(http, config, None, v, c).json()["access_token"]
        alpha = MCPClient(http, raw).connect()
        assert alpha.call("telaryn_whoami")["workspace"] == "alpha"
        v, c = code_for(http, config, passwords, "user-b", "bravo", {READ, PROJECT_READ})
        b_raw = exchange(http, config, None, v, c).json()["access_token"]
        bravo = MCPClient(http, b_raw).connect()
        assert bravo.call("telaryn_whoami")["workspace"] == "bravo"
        record = alpha.call("telaryn_get_ticket", {"reference": "TKT-001"})
        bravo.call("telaryn_get_ticket", {"reference": record["public_id"]}, error=True)
        assert {t["title"] for t in bravo.call("telaryn_list_tickets")["tickets"]} == {
            "bravo ticket", "bravo archived ticket"}
        args = {"project_reference": "PRJ-001", "title": "Socket synthetic ticket",
                "idempotency_key": "socket-retry"}
        bravo.call("telaryn_create_ticket", args, error=True)
        # Independent client connections exercise concurrent requests to the same store.
        def create(_):
            with httpx.Client(base_url=ISSUER, transport=EdgeTransport(port, edge),
                              timeout=10) as other:
                return MCPClient(other, raw).connect().call("telaryn_create_ticket", args)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(create, range(2)))
        assert first["ticket"] == second["ticket"]
        assert sorted([first["replayed"], second["replayed"]]) == [False, True]
        assert revoke(http, config, None, raw).status_code == 200
        assert alpha.request("tools/list", {}).status_code == 401
        assert bravo.call("telaryn_whoami")["workspace"] == "bravo"
        assert store.grants
    assert not store.grants
    with pytest.raises(OSError):
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            pass


@pytest.mark.parametrize("kind", ["missing", "incorrect", "duplicate", "plain", "host"])
def test_direct_socket_cannot_spoof_edge(kind):
    with running() as (config, store, origin, port, edge, passwords, server, thread, http):
        headers = [("Host", config.host), ("X-Forwarded-Proto", "https")]
        if kind != "missing":
            headers.append(("X-Telaryn-Poc-Edge", token_urlsafe(32) if kind == "incorrect" else edge))
        if kind == "duplicate":
            headers.append(("X-Telaryn-Poc-Edge", edge))
        if kind == "plain":
            headers[1] = ("X-Forwarded-Proto", "http")
        if kind == "host":
            headers[0] = ("Host", "foreign.invalid")
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as direct:
            assert direct.get(METADATA, headers=headers).status_code == 403
        assert not store.grants


def test_real_socket_concurrency_limit():
    with running(concurrency=1) as (config, store, origin, port, edge, passwords, server, thread, http):
        with socket.create_connection(("127.0.0.1", port), timeout=2) as slow:
            slow.sendall((
                f"POST /mcp HTTP/1.1\r\nHost: {config.host}\r\n"
                f"X-Telaryn-Poc-Edge: {edge}\r\nX-Forwarded-Proto: https\r\n"
                "Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{"
            ).encode("ascii"))
            until = monotonic() + 2
            while origin.gate.active != 1 and monotonic() < until:
                sleep(0.01)
            assert origin.gate.active == 1
            assert http.get(METADATA).status_code == 429
        until = monotonic() + 2
        while origin.gate.active and monotonic() < until:
            sleep(0.01)
        assert http.get(METADATA).status_code == 200


def test_real_socket_deadline_shuts_down_and_invalidates():
    with running(lifetime=2) as (config, store, origin, port, edge, passwords, server, thread, http):
        assert http.get(METADATA).status_code == 200
        # Fixture-only token: prove deadline invalidates in-memory grants.
        store.issue("user-a", "alpha")
        thread.join(timeout=6)
        assert not thread.is_alive()
        assert not store.grants
        with pytest.raises(httpx.TransportError):
            http.get(METADATA)
