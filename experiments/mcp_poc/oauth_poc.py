"""Isolated Authlib OAuth experiment; synthetic identities and grants only."""
from dataclasses import dataclass, replace
from secrets import compare_digest, token_urlsafe
from time import time
import re

from authlib.integrations.flask_oauth2 import AuthorizationServer
from authlib.oauth2.rfc6749 import AuthorizationCodeMixin, ClientMixin, OAuth2Error
from authlib.oauth2.rfc6749.grants import AuthorizationCodeGrant
from authlib.oauth2.rfc7636 import CodeChallenge
from flask import Flask, jsonify, redirect, render_template_string, request, session
from urllib.parse import urlencode, urlsplit

from authlib.oauth2.rfc7009 import RevocationEndpoint

from auth_server import ALL, RESOURCE, WRITE, Store, digest

ISSUER = "http://127.0.0.1:8767/"
CLIENT_ID = "synthetic-local-client"
CALLBACK = "http://127.0.0.1:8768/callback"
CODE_TTL = 120
TOKEN_TTL = 900
CAPACITY = 64


class Client(ClientMixin):
    def __init__(self, client_id=CLIENT_ID, callback=CALLBACK, auth_method="none", secret_hash=None):
        self.client_id = client_id
        self.callback = callback
        self.auth_method = auth_method
        self.secret_hash = secret_hash

    def get_client_id(self):
        return self.client_id

    def get_default_redirect_uri(self):
        return self.callback

    def get_allowed_scope(self, scope):
        scopes = set((scope or "").split())
        return " ".join(sorted(scopes)) if scopes and scopes <= ALL else None

    def check_redirect_uri(self, redirect_uri):
        return redirect_uri == self.callback

    def check_client_secret(self, client_secret):
        return bool(self.secret_hash and compare_digest(self.secret_hash, digest(client_secret)))

    def check_endpoint_auth_method(self, method, endpoint):
        return endpoint in {"token", "revocation"} and method == self.auth_method

    def check_response_type(self, response_type):
        return response_type == "code"

    def check_grant_type(self, grant_type):
        return grant_type == "authorization_code"


@dataclass(frozen=True)
class Consent:
    user: str
    workspace: str


@dataclass(frozen=True)
class Code(AuthorizationCodeMixin):
    key: str
    client_id: str
    redirect_uri: str
    scope: str
    code_challenge: str
    code_challenge_method: str
    consent: Consent
    resource: str
    expires: float

    def get_redirect_uri(self):
        return self.redirect_uri

    def get_scope(self):
        return self.scope


def build_authorization_app(store: Store, *, login_hashes=None, external=None):
    """Optional browser mode accepts process-local synthetic login codes."""
    browser_mode = login_hashes is not None
    issuer = ISSUER if external is None else external.issuer
    callback = CALLBACK if external is None else external.callback
    client_id = CLIENT_ID if external is None else external.client_id
    auth_method = "none" if external is None else external.auth_method
    secret_hash = None if external is None else external.secret_hash
    if external is not None and (not browser_mode or store.client != client_id
                                 or store.resource != external.resource):
        raise ValueError("External simulation requires matching store and browser login.")
    if browser_mode and (set(login_hashes) != set(store.users)
                         or len(set(login_hashes.values())) != len(login_hashes)):
        raise ValueError("Distinct synthetic login credentials required.")
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=token_urlsafe(32),
        SESSION_COOKIE_HTTPONLY=True,
        # External OAuth needs a cookie on cross-site top-level GET redirects.
        # POSTs still require exact origin and single-use transaction nonces.
        SESSION_COOKIE_SAMESITE="Lax" if external is not None else "Strict",
        TRUSTED_HOSTS=[urlsplit(issuer).hostname],
        SESSION_COOKIE_SECURE=external is not None,
        MAX_CONTENT_LENGTH=16384,
        OAUTH2_SCOPES_SUPPORTED=sorted(ALL),
        OAUTH2_TOKEN_EXPIRES_IN={"authorization_code": TOKEN_TTL},
        OAUTH2_REFRESH_TOKEN_GENERATOR=False,
    )
    if browser_mode:
        app.config.update(SESSION_COOKIE_NAME="telaryn_synthetic_oauth",
                          SESSION_COOKIE_PATH="/authorize",
                          PERMANENT_SESSION_LIFETIME=900)
    client = Client(client_id, callback, auth_method, secret_hash)
    failed_logins = 0
    codes: dict[str, Code] = {}
    consumed: dict[str, str] = {}
    pending_consents: dict[str, dict] = {}
    pending_logins: dict[str, dict] = {}
    authenticated: dict[str, dict] = {}

    def prune(table):
        for key in list(table):
            if table[key]["expires"] <= time():
                del table[key]
    app.extensions["synthetic_oauth_codes"] = codes

    def allowed(consent, scopes):
        role = store.members.get((consent.user, consent.workspace))
        return (store.users.get(consent.user) is True
                and role in {"owner", "reader"}
                and set(scopes) <= (ALL if role == "owner" else ALL - {WRITE}))

    def save_token(token, oauth_request):
        code = oauth_request.authorization_code
        raw = token["access_token"]
        store.issue(code.consent.user, code.consent.workspace,
                    scopes=set(code.scope.split()), lifetime=token["expires_in"],
                    resource=code.resource, raw=raw)
        consumed[code.key] = digest(raw)
        # Opaque token is bound to the resource by its server-side grant.
        token["resource"] = code.resource

    server = AuthorizationServer(
        app, query_client=lambda candidate: client if candidate == client_id else None,
        save_token=save_token,
    )

    class Grant(AuthorizationCodeGrant):
        TOKEN_ENDPOINT_AUTH_METHODS = [auth_method]

        def save_authorization_code(self, raw_code, oauth_request):
            data = oauth_request.payload.data
            key = digest(raw_code)
            codes[key] = Code(
                key, oauth_request.client.get_client_id(), data["redirect_uri"],
                oauth_request.scope, data["code_challenge"], data["code_challenge_method"],
                oauth_request.user, data["resource"], time() + CODE_TTL,
            )

        def query_authorization_code(self, raw_code, oauth_client):
            key = digest(raw_code)
            if key in consumed:
                grant_key = consumed[key]
                # Replay of a consumed code by this registered client invalidates
                # the token issued from that code, without retaining raw secrets.
                grant = store.grants.get(grant_key)
                if grant:
                    store.grants[grant_key] = replace(grant, revoked=True)
                return None
            code = codes.get(key)
            if (code is None or code.expires <= time()
                    or code.client_id != oauth_client.get_client_id()
                    or code.resource != request.form.get("resource")
                    or not allowed(code.consent, code.scope.split())):
                return None
            return code

        def delete_authorization_code(self, authorization_code):
            codes.pop(authorization_code.key, None)

        def authenticate_user(self, authorization_code):
            return authorization_code.consent

    server.register_grant(Grant, [CodeChallenge(required=True)])

    @dataclass(frozen=True)
    class Revocable:
        key: str
        client_id: str

        def check_client(self, oauth_client):
            return self.client_id == oauth_client.get_client_id()

    class Revoke(RevocationEndpoint):
        CLIENT_AUTH_METHODS = [auth_method]

        def query_token(self, raw, hint):
            key = digest(raw)
            grant = store.grants.get(key)
            return Revocable(key, grant.client) if grant else None

        def revoke_token(self, token, oauth_request):
            grant = store.grants[token.key]
            store.grants[token.key] = replace(grant, revoked=True)

    server.register_endpoint(Revoke)

    def client_fields():
        if auth_method == "client_secret_basic":
            return set()
        if auth_method == "client_secret_post":
            return {"client_id", "client_secret"}
        return {"client_id"}

    @app.post("/revoke")
    def revoke():
        if (request.args or request.mimetype != "application/x-www-form-urlencoded"
                or not (client_fields() | {"token"}) <= set(request.form)
                or set(request.form) - (client_fields() | {"token", "token_type_hint"})
                or any(len(request.form.getlist(k)) != 1 for k in request.form)):
            return error("invalid_request")
        with store.lock:
            return server.create_endpoint_response("revocation")

    @app.before_request
    def local_bounds():
        if len(request.query_string) > 2048:
            return error("invalid_request")
        if external is not None:
            if request.scheme != "https" or request.host != external.host:
                return error("invalid_origin", 403)
            if request.method == "POST" and request.path.startswith("/authorize"):
                if request.headers.get("Origin") != issuer.rstrip("/"):
                    return error("invalid_origin", 403)

    @app.route("/authorize/login", methods=["GET", "POST"])
    def login():
        nonlocal failed_logins
        if not browser_mode:
            return error("not_found", 404)
        with store.lock:
            if request.method == "GET":
                if not session.get("login_query"):
                    return error("invalid_request")
                nonce = token_urlsafe(32)
                if external is not None:
                    prune(pending_logins)
                    if len(pending_logins) >= CAPACITY:
                        return error("temporarily_unavailable", 503)
                    pending_logins[digest(nonce)] = {
                        "query": session["login_query"], "expires": time() + CODE_TTL}
                session["login_nonce"] = nonce
                return render_template_string(
                    """<!doctype html><html lang="en"><meta charset="utf-8">
                    <title>Telaryn synthetic sign in</title>
                    <h1>Telaryn synthetic OAuth</h1>
                    <p>Local experiment only. Never enter your real Telaryn credentials.</p>
                    <form method="post">
                    <input type="hidden" name="nonce" value="{{ nonce }}">
                    <p><label>User <select name="user"><option>user-a</option>
                    <option>user-b</option></select></label></p>
                    <p><label>Temporary login code <input name="password" type="password"
                    required autocomplete="off"></label></p>
                    <button type="submit">Sign in</button></form></html>""", nonce=nonce)
            form = request.form
            nonce = session.pop("login_nonce", "")
            pending = session.pop("login_query", None)
            if external is not None:
                record = pending_logins.pop(digest(nonce), None)
                if (not record or record["expires"] <= time()
                        or record["query"] != pending):
                    return error("invalid_login", 400)
            if (not pending or not nonce or set(form) != {"nonce", "user", "password"}
                    or any(len(form.getlist(k)) != 1 for k in form)
                    or not compare_digest(nonce.encode(), form["nonce"].encode())):
                return error("invalid_login", 400)
            if failed_logins >= 8:
                return error("login_limit_reached", 429)
            user = form["user"]
            expected = login_hashes.get(user)
            if (not expected or not store.users.get(user)
                    or not compare_digest(expected, digest(form["password"]))):
                failed_logins += 1
                return error("invalid_login", 401)
            session.clear()
            session["synthetic_user"] = user
            session["login_request"] = digest(urlencode(sorted(pending.items())))
            if external is not None:
                prune(authenticated)
                if len(authenticated) >= CAPACITY:
                    return error("temporarily_unavailable", 503)
                handle = token_urlsafe(32)
                authenticated[digest(handle)] = {
                    "user": user, "request": session["login_request"],
                    "expires": time() + CODE_TTL}
                session["login_handle"] = handle
            session.permanent = True
            return redirect("/authorize?" + urlencode(pending), code=303)


    @app.after_request
    def no_cache(response):
        response.headers["Cache-Control"] = "no-store"
        # A no-referrer HTML document can emit Origin: null on a form POST.
        # Permit origin-only referrers on external login/consent documents;
        # never disclose their path/query, and keep redirects/API errors private.
        form_page = (external is not None and request.method == "GET"
                     and request.path in {"/authorize", "/authorize/login"}
                     and response.status_code == 200
                     and response.mimetype == "text/html")
        response.headers["Referrer-Policy"] = "strict-origin" if form_page else "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; form-action 'self' " + callback + "; "
            "frame-ancestors 'none'; base-uri 'none'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/.well-known/oauth-authorization-server")
    def metadata():
        return jsonify(issuer=issuer, authorization_endpoint=issuer + "authorize",
                       token_endpoint=issuer + "token",
                       revocation_endpoint=issuer + "revoke",
                       revocation_endpoint_auth_methods_supported=[auth_method],
                       response_types_supported=["code"],
                       grant_types_supported=["authorization_code"],
                       code_challenge_methods_supported=["S256"],
                       token_endpoint_auth_methods_supported=[auth_method],
                       scopes_supported=sorted(ALL))

    def error(name, status=400):
        return jsonify(error=name), status

    @app.route("/authorize", methods=["GET", "POST"])
    def authorize():
        # Test fixtures may inject a session; browser mode requires a temporary login.
        user = session.get("synthetic_user")
        with store.lock:
            args = request.args
            required = {"response_type", "client_id", "redirect_uri", "scope",
                        "state", "code_challenge", "code_challenge_method", "resource"}
            # ChatGPT includes the optional OIDC language preference on its
            # OAuth request. Accept only this known extension; it cannot
            # affect identity, workspace, permission or token issuance.
            if (not required <= set(args) <= required | {"ui_locales"}
                    or any(len(args.getlist(k)) != 1 for k in args)
                    or ("ui_locales" in args and (
                        len(args["ui_locales"]) > 128
                        or not re.fullmatch(
                            r"[A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*"
                            r"(?: [A-Za-z]{1,8}(?:-[A-Za-z0-9]{1,8})*)*",
                            args["ui_locales"])))
                    or not args.get("state") or not args.get("code_challenge")
                    or args.get("code_challenge_method") != "S256"
                    or args.get("redirect_uri") != callback
                    or args.get("client_id") != client_id
                    or args.get("response_type") != "code"):
                return error("invalid_request")
            if args["resource"] != store.resource:
                return error("invalid_target")
            try:
                grant = server.get_consent_grant(end_user=user)
            except OAuth2Error as exc:
                return error(exc.error)
            fresh_login = (not browser_mode or session.get("login_request") ==
                           digest(urlencode(sorted(args.items()))))
            if external is not None:
                handle = session.get("login_handle", "")
                record = authenticated.get(digest(handle))
                fresh_login = (fresh_login and record is not None
                               and record["expires"] > time()
                               and record["user"] == user
                               and record["request"] == session.get("login_request"))
            if not store.users.get(user) or not fresh_login:
                if browser_mode and request.method == "GET":
                    session.clear()
                    session["login_query"] = args.to_dict()
                    return redirect("/authorize/login", code=303)
                return error("authentication_required", 401)
            scopes = grant.request.scope.split()
            workspaces = sorted(w for u, w in store.members
                                if u == user and allowed(Consent(user, w), scopes))
            if request.method == "GET":
                nonce = token_urlsafe(32)
                for key in list(pending_consents):
                    if pending_consents[key]["expires"] <= time():
                        del pending_consents[key]
                if len(pending_consents) >= CAPACITY:
                    return error("temporarily_unavailable", 503)
                pending_consents[digest(nonce)] = {"nonce": nonce, "params": args.to_dict(),
                                                   "user": user, "expires": time() + CODE_TTL}
                session["consent"] = nonce
                if browser_mode:
                    return render_template_string(
                        """<!doctype html><html lang="en"><meta charset="utf-8">
                        <title>Authorize Telaryn synthetic connector</title>
                        <h1>Authorize local synthetic connector</h1>
                        <p>Signed in as {{ user }}. Client: {{ client }}.</p>
                        <p>Requested permissions: {{ scopes | join(", ") }}</p>
                        <form method="post">
                        <input type="hidden" name="consent_nonce" value="{{ nonce }}">
                        <p><label>Workspace <select name="workspace">
                        {% for w in workspaces %}<option>{{ w }}</option>{% endfor %}
                        {% if not workspaces %}<option value="">No eligible workspace</option>{% endif %}
                        </select></label></p>
                        <button name="decision" value="approve" {% if not workspaces %}disabled{% endif %}>Approve</button>
                        <button name="decision" value="deny">Deny</button></form></html>""",
                        user=user, client=client_id, scopes=scopes, nonce=nonce,
                        workspaces=workspaces)
                return jsonify(user=user, workspaces=workspaces, scopes=scopes,
                               consent_nonce=nonce)
            if external is not None:
                authenticated.pop(digest(session.pop("login_handle", "")), None)
            nonce = session.pop("consent", None)
            pending = pending_consents.pop(digest(nonce), None) if nonce else None
            form = request.form
            if (not pending or pending["expires"] <= time() or pending["user"] != user
                    or pending["params"] != args.to_dict()
                    or set(form) != {"consent_nonce", "workspace", "decision"}
                    or any(len(form.getlist(k)) != 1 for k in form)
                    or not compare_digest(pending["nonce"].encode(), form["consent_nonce"].encode())):
                return error("invalid_consent")
            if form["decision"] == "deny":
                return server.create_authorization_response(grant=grant, grant_user=None)
            if form["decision"] != "approve" or form["workspace"] not in workspaces:
                return error("access_denied", 403)
            if len(codes) + len(consumed) >= CAPACITY:
                return error("temporarily_unavailable", 503)
            return server.create_authorization_response(
                grant=grant, grant_user=Consent(user, form["workspace"]))

    @app.post("/token")
    def token():
        if (request.args or request.mimetype != "application/x-www-form-urlencoded"
                or set(request.form) != (client_fields() | {"grant_type", "code",
                                         "redirect_uri", "code_verifier", "resource"})
                or any(len(request.form.getlist(k)) != 1 for k in request.form)):
            return error("invalid_request")
        if request.form["resource"] != store.resource:
            return error("invalid_target")
        # Serializes code lookup, PKCE validation, issuance and consumption.
        # A real implementation needs durable transactional storage.
        with store.lock:
            return server.create_token_response()

    return app
