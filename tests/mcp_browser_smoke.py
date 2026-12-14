"""Opt-in real Chromium smoke of Telaryn's development OAuth adapter.

Run from a fresh Python process, never imported by normal pytest. All
application state and TLS files are disposable; no external server,
production data, public tunnel, or existing browser profile is used.
"""
from __future__ import annotations

import argparse
from base64 import urlsafe_b64encode
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from ipaddress import ip_address
import os
from pathlib import Path
import secrets
import socket
import ssl
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

ROOT = Path(__file__).resolve().parents[1]
CLIENT = "local-browser-smoke"
OWNER = "browser-owner@example.com"
OTHER = "browser-other@example.com"
PASSWORD = secrets.token_urlsafe(24)


class SmokeFailure(RuntimeError):
    """Controlled, non-secret diagnostic label."""


def require(condition, label):
    if not condition:
        raise SmokeFailure(label)


def digest_challenge(verifier):
    return urlsafe_b64encode(sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")


def certificate(directory):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Telaryn disposable browser test")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([
                x509.DNSName("localhost"), x509.IPAddress(ip_address("127.0.0.1")),
            ]), critical=False).sign(key, hashes.SHA256()))
    cert_path, key_path = directory / "local-cert.pem", directory / "local-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    with os.fdopen(os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(key.private_bytes(serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return cert_path, key_path


def isolated_environment(directory, issuer, callback):
    # Read no repository .env and inherit no application/provider/proxy secrets.
    # This is a standalone process; only basic OS/browser cache paths survive.
    keep = {"PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT",
            "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "LOCALAPPDATA",
            "APPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "ALLUSERSPROFILE",
            "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "LANG", "LC_ALL"}
    clean = {k: v for k, v in os.environ.items() if k.upper() in keep}
    os.environ.clear()
    os.environ.update(clean)
    os.chdir(directory)
    sys.path.insert(0, str(ROOT))
    # Relative SQLite URL resolves only inside this newly allocated directory.
    os.environ.update({
        "DATABASE_URL": "sqlite:///./browser-smoke.db", "ENVIRONMENT": "development",
        "ATLAS_BOOTSTRAP_USER_EMAIL": "browser-bootstrap@example.com",
        "AI_PROVIDER": "none", "ATLAS_SESSION_COOKIE_SECURE": "true",
        "ATLAS_FRONTEND_ORIGINS": issuer, "MCP_OAUTH_DEV_ENABLED": "true",
        "MCP_OAUTH_ISSUER": issuer, "MCP_OAUTH_CLIENT_ID": CLIENT,
        "MCP_OAUTH_REDIRECT_URI": callback, "ATLAS_LOG_LEVEL": "WARNING",
        "NO_PROXY": "localhost,127.0.0.1",
    })


def seed_database():
    from alembic import command
    from alembic.config import Config
    from app.core.config import settings

    require(settings.database_url == "sqlite:///./browser-smoke.db",
            "Unexpected application database configuration.")
    require(settings.environment == "development" and settings.ai_provider == "none",
            "Unexpected environment or provider.")
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", settings.database_url)
    command.upgrade(cfg, "head")
    from app.db.session import SessionLocal, engine
    from app.models.user import User
    from app.models.workspace import Workspace
    from app.models.workspace_membership import WorkspaceMembership
    from app.services.auth import hash_password

    require(str(engine.url) == settings.database_url, "Unexpected database engine.")
    with SessionLocal() as db:
        owner = User(email=OWNER, display_name="Synthetic owner", password_hash=hash_password(PASSWORD))
        other = User(email=OTHER, display_name="Synthetic other", password_hash=owner.password_hash)
        db.add_all([owner, other])
        db.flush()
        alpha, bravo, limited, foreign = [
            Workspace(name=name, created_by_user_id=user.id)
            for name, user in (("Alpha", owner), ("Bravo <private test>", owner),
                               ("Limited", owner), ("Foreign", other))
        ]
        db.add_all([alpha, bravo, limited, foreign])
        db.flush()
        db.add_all([
            WorkspaceMembership(user_id=owner.id, workspace_id=alpha.id, role="owner"),
            WorkspaceMembership(user_id=owner.id, workspace_id=bravo.id, role="owner"),
            WorkspaceMembership(user_id=owner.id, workspace_id=limited.id, role="member"),
            WorkspaceMembership(user_id=other.id, workspace_id=foreign.id, role="owner"),
        ])
        db.flush()
        ids = (alpha.id, bravo.id, limited.id, foreign.id)
        db.commit()
    return ids


def local_app(issuer, callback):
    """Expose only reviewed adapter paths plus harmless harness-only pages."""
    from app.main import app
    from starlette.responses import HTMLResponse, PlainTextResponse

    issuer_host = urlsplit(issuer).netloc
    callback_host = urlsplit(callback).netloc
    allowed = {
        ("GET", "/health"), ("POST", "/auth/login"), ("GET", "/auth/session"),
        ("DELETE", "/auth/session"), ("GET", "/mcp-oauth/authorize"),
        ("POST", "/mcp-oauth/decision"), ("POST", "/mcp-oauth/token"),
        ("POST", "/mcp-oauth/resume"),
        ("POST", "/mcp-oauth/revoke"),
        ("GET", "/.well-known/oauth-authorization-server"),
    }
    login_page = """<!doctype html><html lang="en"><title>Disposable test login</title>
<h1>Disposable test login</h1><form id="login">
<label>Email <input name="email" type="email" required></label>
<label>Password <input name="password" type="password" required></label>
<button>Sign in</button></form><p id="result" role="status"></p>
<script>document.querySelector('#login').addEventListener('submit', async e => {
e.preventDefault(); const data = Object.fromEntries(new FormData(e.target));
const response = await fetch('/auth/login', {method:'POST',
headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
document.querySelector('#result').textContent = response.ok ? 'Signed in' : 'Login failed';
});</script></html>"""
    observed = []

    async def wrapper(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        host = [v.decode("ascii", "replace") for k, v in scope["headers"] if k == b"host"]
        path, method = scope["path"], scope["method"]
        if host == [issuer_host] and (method, path) in allowed:
            if path == "/mcp-oauth/decision":
                headers = scope["headers"]
                # Only categorical transport evidence; no cookies or values printed.
                observed.append({
                    "origin_ok": [v for k, v in headers if k == b"origin"] == [issuer.encode()],
                    "referer_origin_only": [v for k, v in headers if k == b"referer"] == [(issuer + "/").encode()],
                    "cookie_present": any(k == b"cookie" for k, _ in headers),
                })
            return await app(scope, receive, send)
        if method == "GET" and host == [issuer_host] and path == "/_browser_test/login":
            response = HTMLResponse(login_page, headers={"Cache-Control": "no-store"})
        elif method == "GET" and host == [callback_host] and path in ("/callback", "/start"):
            # The callback never reflects or logs query parameters.
            response = HTMLResponse("<!doctype html><html lang='en'><title>Local client</title>"
                                    "<h1>Local client</h1></html>",
                                    headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        else:
            response = PlainTextResponse("Not found", status_code=404)
        await response(scope, receive, send)

    return wrapper, observed


@contextmanager
def serve(wrapper, listener, cert, key, issuer):
    import httpx
    import uvicorn

    config = uvicorn.Config(wrapper, host="127.0.0.1", port=listener.getsockname()[1],
                            ssl_certfile=str(cert), ssl_keyfile=str(key),
                            lifespan="off", proxy_headers=False, access_log=False,
                            log_level="critical", timeout_keep_alive=2,
                            timeout_graceful_shutdown=3)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        with httpx.Client(verify=ssl.create_default_context(cafile=str(cert)),
                          trust_env=False, timeout=1) as client:
            while time.monotonic() < deadline:
                try:
                    if client.get(issuer + "/health").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(.1)
            else:
                raise SmokeFailure("Disposable HTTPS server did not become ready.")
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=8)
        require(not thread.is_alive(), "Disposable HTTPS server did not stop.")


def exercise(issuer, callback, cert, ids, observed, headed):
    import httpx
    from playwright.sync_api import sync_playwright, expect
    from sqlalchemy import func, select
    from app.db.session import SessionLocal
    from app.models.mcp_grant import MCPGrant
    from app.services.mcp_grants import MCPBinding, verify_mcp_grant
    from app.services.mcp_authorization import PROJECT_READ, TICKET_READ, MCPAccessDenied

    alpha, bravo, limited, foreign = ids
    resource = issuer + "/mcp"
    callback_origin = callback.rsplit("/", 1)[0]

    def new_request():
        verifier = secrets.token_urlsafe(48)
        state = secrets.token_urlsafe(24)
        params = {"response_type": "code", "client_id": CLIENT, "redirect_uri": callback,
                  "resource": resource, "scope": PROJECT_READ, "state": state,
                  "code_challenge": digest_challenge(verifier), "code_challenge_method": "S256"}
        return issuer + "/mcp-oauth/authorize?" + urlencode(params), verifier, state

    def from_client(page, url):
        page.goto(callback_origin + "/start")
        # Create an actual browser link; no synthetic Origin/Cookie headers.
        page.evaluate("(url) => {const a=document.createElement('a'); a.href=url; "
                      "a.textContent='Request access'; document.body.appendChild(a)}", url)
        page.get_by_role("link", name="Request access").click()

    def login(page):
        page.goto(issuer + "/_browser_test/login")
        page.get_by_label("Email").fill(OWNER)
        page.get_by_label("Password").fill(PASSWORD)
        page.get_by_role("button", name="Sign in").click()
        expect(page.get_by_role("status")).to_have_text("Signed in")

    def result(page, state):
        page.wait_for_url(callback + "?*")
        parsed = urlsplit(page.url)
        require(parsed.scheme + "://" + parsed.netloc + parsed.path == callback,
                "Wrong callback destination.")
        fields = parse_qs(parsed.query, strict_parsing=True)
        require(fields.get("state") == [state], "Callback state mismatch.")
        return fields

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=not headed, args=["--no-proxy-server"])
        # Self-signed local certificate only; this is not a browser trust test.
        context = browser.new_context(ignore_https_errors=True, service_workers="block")
        context.set_default_timeout(12000)
        context.route("**/*", lambda route: route.continue_()
                      if route.request.url.startswith((issuer + "/", callback_origin + "/"))
                      else route.abort())
        try:
            page = context.new_page()
            url, verifier, state = new_request()
            from_client(page, url)
            expect(page.get_by_role("heading", name="Sign in required")).to_be_visible()
            handoffs = [c for c in context.cookies(issuer) if c["name"] == "__Host-telaryn_mcp_handoff"]
            require(len(handoffs) == 1 and handoffs[0]["secure"] and handoffs[0]["httpOnly"]
                    and handoffs[0]["sameSite"] == "Strict", "Unexpected handoff cookie attributes.")
            print("PASS 1: unauthenticated browser receives bounded login handoff", flush=True)

            page.get_by_label("Email").fill(OWNER)
            page.get_by_label("Password").fill(PASSWORD)
            page.get_by_role("button", name="Sign in and continue").click()
            expect(page.get_by_role("heading", name="Connect to Telaryn")).to_be_visible()
            require(not any(c["name"] == "__Host-telaryn_mcp_handoff" for c in context.cookies(issuer)),
                    "Consumed handoff cookie was retained.")
            cookies = [c for c in context.cookies(issuer) if c["name"] == "atlas_session"]
            require(len(cookies) == 1 and cookies[0]["secure"] and cookies[0]["httpOnly"]
                    and cookies[0]["sameSite"] == "Lax", "Unexpected session cookie attributes.")
            radios = page.get_by_role("radio")
            expect(radios).to_have_count(2)
            require(set(radios.evaluate_all("(nodes) => nodes.map(n => Number(n.value))")) == {alpha, bravo},
                    "Workspace isolation failed.")
            require(not any(radios.nth(i).is_checked() for i in range(2)), "Default workspace selected.")
            expect(page.get_by_text("Bravo <private test>", exact=True)).to_be_visible()
            expect(page.get_by_text("Read projects", exact=True)).to_be_visible()
            expect(page.get_by_text("Read tickets", exact=True)).to_have_count(0)
            print("PASS 2: real login handoff, secure cookies and filtered consent", flush=True)

            radio = page.get_by_role("radio", name="Bravo <private test>")
            radio.check()
            page.get_by_role("button", name="Authorize").click()
            fields = result(page, state)
            require(set(fields) == {"state", "code"} and len(fields["code"]) == 1,
                    "Unexpected authorization callback.")
            code = fields["code"][0]
            require(observed and all(observed[-1].values()), "Browser form transport mismatch.")
            require(not context.cookies(callback_origin), "Issuer cookie reached callback host.")
            print("PASS 3: browser approval, Origin, origin-only referrer and exact callback", flush=True)

            with httpx.Client(verify=ssl.create_default_context(cafile=str(cert)),
                              trust_env=False, timeout=10) as client:
                data = {"grant_type": "authorization_code", "client_id": CLIENT,
                        "resource": resource, "redirect_uri": callback, "code": code,
                        "code_verifier": verifier}
                token_response = client.post(issuer + "/mcp-oauth/token", data=data)
                require(token_response.status_code == 200, "Independent token exchange failed.")
                token = token_response.json()
                require(token["scope"] == PROJECT_READ and token["expires_in"] == 900
                        and token["token_type"] == "Bearer", "Unexpected token metadata.")
            with SessionLocal() as db:
                binding = MCPBinding(issuer, CLIENT, resource)
                principal = verify_mcp_grant(db, token=token["access_token"], binding=binding,
                                             required_scope=PROJECT_READ)
                require(principal.workspace_id == bravo, "Grant workspace mismatch.")
                try:
                    verify_mcp_grant(db, token=token["access_token"], binding=binding,
                                     required_scope=TICKET_READ)
                except MCPAccessDenied:
                    pass
                else:
                    raise SmokeFailure("Grant scope escalation succeeded.")
                require(db.scalar(select(func.count()).select_from(MCPGrant)) == 1,
                        "Unexpected grant count.")
            with httpx.Client(verify=ssl.create_default_context(cafile=str(cert)),
                              trust_env=False, timeout=10) as client:
                replay = client.post(issuer + "/mcp-oauth/token", data=data)
                require(replay.status_code == 400 and replay.json() == {"error": "invalid_grant"},
                        "Authorization-code replay not rejected.")
            with SessionLocal() as db:
                try:
                    verify_mcp_grant(db, token=token["access_token"], binding=binding,
                                     required_scope=PROJECT_READ)
                except MCPAccessDenied:
                    pass
                else:
                    raise SmokeFailure("Replay-linked grant remained usable.")
            print("PASS 4: independent TLS exchange, scope binding and durable replay revocation", flush=True)

            url, _, state = new_request()
            from_client(page, url)
            page.get_by_role("radio", name="Alpha").check()
            page.get_by_role("button", name="Deny").click()
            fields = result(page, state)
            require(fields == {"state": [state], "error": ["access_denied"]}, "Wrong denial callback.")
            require(all(observed[-1].values()), "Denial browser form transport mismatch.")
            with SessionLocal() as db:
                require(db.scalar(select(func.count()).select_from(MCPGrant)) == 1,
                        "Denial created a grant.")
            print("PASS 5: real browser denial with selected workspace creates no grant", flush=True)
        finally:
            context.close()
            browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headed", action="store_true", help="Show the disposable Chromium window.")
    args = parser.parse_args()
    original = Path.cwd()
    # Pre-bind an OS-assigned loopback port; never bind a public interface.
    with tempfile.TemporaryDirectory(prefix="telaryn-browser-") as temporary:
        directory = Path(temporary)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(32)
            port = listener.getsockname()[1]
            issuer = f"https://127.0.0.1:{port}"
            callback = f"https://localhost:{port}/callback"
            try:
                isolated_environment(directory, issuer, callback)
                cert, key = certificate(directory)
                ids = seed_database()
                wrapper, observed = local_app(issuer, callback)
                with serve(wrapper, listener, cert, key, issuer):
                    exercise(issuer, callback, cert, ids, observed, args.headed)
            finally:
                try:
                    module = sys.modules.get("app.db.session")
                    if module is not None:
                        module.engine.dispose()
                finally:
                    os.chdir(original)
    print("PASS: disposable browser smoke completed; temporary files removed.", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Browser exceptions may contain callback URLs, cookies or form data.
        # Only controlled stage labels or exception class are printed.
        if isinstance(error, SmokeFailure):
            print("FAIL:", str(error), file=sys.stderr)
        else:
            print("FAIL:", type(error).__name__, file=sys.stderr)
        raise SystemExit(1) from None
