"""Test-only Authlib OAuth authorization-code experiment.

No runnable listener, real login, real credentials, or production integration.
Flask's test client supplies synthetic authenticated sessions; the existing MCP
ASGI test client exercises the resource server with issued opaque tokens.
"""
from dataclasses import dataclass, replace
from secrets import compare_digest, token_urlsafe
from time import time

from authlib.integrations.flask_oauth2 import AuthorizationServer
from authlib.oauth2.rfc6749 import AuthorizationCodeMixin, ClientMixin, OAuth2Error
from authlib.oauth2.rfc6749.grants import AuthorizationCodeGrant
from authlib.oauth2.rfc7636 import CodeChallenge
from flask import Flask, jsonify, request, session

from auth_server import ALL, RESOURCE, WRITE, Store, digest

ISSUER = "http://127.0.0.1:8767"
CLIENT_ID = "synthetic-local-client"
CALLBACK = "http://127.0.0.1:8768/callback"
CODE_TTL = 120
TOKEN_TTL = 900
CAPACITY = 64


class Client(ClientMixin):
    def get_client_id(self):
        return CLIENT_ID

    def get_default_redirect_uri(self):
        return CALLBACK

    def get_allowed_scope(self, scope):
        scopes = set((scope or "").split())
        return " ".join(sorted(scopes)) if scopes and scopes <= ALL else None

    def check_redirect_uri(self, redirect_uri):
        return redirect_uri == CALLBACK

    def check_client_secret(self, client_secret):
        return False

    def check_endpoint_auth_method(self, method, endpoint):
        return endpoint == "token" and method == "none"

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


def build_authorization_app(store: Store):
    """Return a test app; caller must supply an isolated synthetic store."""
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=token_urlsafe(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        TRUSTED_HOSTS=["127.0.0.1"],
        MAX_CONTENT_LENGTH=16384,
        OAUTH2_SCOPES_SUPPORTED=sorted(ALL),
        OAUTH2_TOKEN_EXPIRES_IN={"authorization_code": TOKEN_TTL},
        OAUTH2_REFRESH_TOKEN_GENERATOR=False,
    )
    client = Client()
    codes: dict[str, Code] = {}
    consumed: dict[str, str] = {}
    pending_consents: dict[str, dict] = {}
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
        app, query_client=lambda client_id: client if client_id == CLIENT_ID else None,
        save_token=save_token,
    )

    class Grant(AuthorizationCodeGrant):
        TOKEN_ENDPOINT_AUTH_METHODS = ["none"]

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

    @app.after_request
    def no_cache(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/.well-known/oauth-authorization-server")
    def metadata():
        return jsonify(issuer=ISSUER, authorization_endpoint=ISSUER + "/authorize",
                       token_endpoint=ISSUER + "/token",
                       response_types_supported=["code"],
                       grant_types_supported=["authorization_code"],
                       code_challenge_methods_supported=["S256"],
                       token_endpoint_auth_methods_supported=["none"],
                       scopes_supported=sorted(ALL))

    def error(name, status=400):
        return jsonify(error=name), status

    @app.route("/authorize", methods=["GET", "POST"])
    def authorize():
        # No login route by design: tests establish this session explicitly.
        # The caller cannot choose the authenticated identity via HTTP parameters.
        user = session.get("synthetic_user")
        with store.lock:
            if not store.users.get(user):
                return error("authentication_required", 401)
            args = request.args
            if (set(args) != {"response_type", "client_id", "redirect_uri", "scope",
                              "state", "code_challenge", "code_challenge_method", "resource"}
                    or any(len(args.getlist(k)) != 1 for k in args)
                    or not args.get("state") or not args.get("code_challenge")
                    or args.get("code_challenge_method") != "S256"
                    or args.get("redirect_uri") != CALLBACK
                    or args.get("client_id") != CLIENT_ID
                    or args.get("response_type") != "code"):
                return error("invalid_request")
            if args["resource"] != RESOURCE:
                return error("invalid_target")
            try:
                grant = server.get_consent_grant(end_user=user)
            except OAuth2Error as exc:
                return error(exc.error)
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
                return jsonify(user=user, workspaces=workspaces, scopes=scopes,
                               consent_nonce=nonce)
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
                or set(request.form) != {"grant_type", "client_id", "code",
                                         "redirect_uri", "code_verifier", "resource"}
                or any(len(request.form.getlist(k)) != 1 for k in request.form)):
            return error("invalid_request")
        if request.form["resource"] != RESOURCE:
            return error("invalid_target")
        # Serializes code lookup, PKCE validation, issuance and consumption.
        # A real implementation needs durable transactional storage.
        with store.lock:
            return server.create_token_response()

    return app
