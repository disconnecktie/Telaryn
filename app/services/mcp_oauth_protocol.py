"""Authlib protocol validation for the development-only MCP OAuth adapter.

Authlib validates request semantics and the public-client registration.
Telaryn's existing transaction services alone create consent, issue codes,
consume codes, persist grants, and revoke credentials. No Authlib token
generator, separate credential store, Flask app, or new issuance path.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest

from authlib.oauth2.rfc6749 import AuthorizationServer, ClientMixin, OAuth2Request
from authlib.oauth2.rfc6749.grants import AuthorizationCodeGrant
from authlib.oauth2.rfc6749.requests import BasicOAuth2Payload
from authlib.oauth2.rfc7636 import CodeChallenge
from authlib.oauth2.rfc7636.challenge import create_s256_code_challenge
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.mcp_authorization_code import MCPAuthorizationCode as Code
from app.services.mcp_authorization import READ_SCOPES
from app.services.mcp_codes import MCPCodeRegistration, CODE_PATTERN


class RegisteredClient(ClientMixin):
    def __init__(self, registration):
        self.registration = registration

    def get_client_id(self):
        return self.registration.binding.client_id

    def get_default_redirect_uri(self):
        # Require the explicit registered redirect on every request.
        return None

    def check_redirect_uri(self, redirect_uri):
        return redirect_uri == self.registration.redirect_uri

    def get_allowed_scope(self, scope):
        parts = (scope or "").split(" ")
        return " ".join(sorted(parts)) if (
            parts and len(parts) == len(set(parts)) and set(parts) <= READ_SCOPES
        ) else None

    def check_client_secret(self, client_secret):
        return False

    def check_endpoint_auth_method(self, method, endpoint):
        return method == "none" and endpoint in {"token", "revocation"}

    def check_response_type(self, response_type):
        return response_type == "code"

    def check_grant_type(self, grant_type):
        return grant_type == "authorization_code"


class ParsedRequest(OAuth2Request):
    """Bridge already-bounded singleton parameters; never reparse raw HTTP."""

    def __init__(self, method, uri, fields):
        super().__init__(method, uri)
        self.payload = BasicOAuth2Payload(dict(fields))

    @property
    def form(self):
        return self.payload.data if self.method == "POST" else {}

    @property
    def args(self):
        return self.payload.data if self.method == "GET" else {}


@dataclass(frozen=True)
class CodeProof:
    """Read-only snapshot; deliberately carries no user/workspace authority."""

    redirect_uri: str
    code_challenge: str
    code_challenge_method: str = "S256"

    def get_redirect_uri(self):
        return self.redirect_uri


def _constant_time_s256(verifier, challenge):
    return compare_digest(create_s256_code_challenge(verifier), challenge)


class S256Challenge(CodeChallenge):
    DEFAULT_CODE_CHALLENGE_METHOD = "S256"
    SUPPORTED_CODE_CHALLENGE_METHOD = ["S256"]
    CODE_CHALLENGE_METHODS = {"S256": _constant_time_s256}


class ValidationGrant(AuthorizationCodeGrant):
    TOKEN_ENDPOINT_AUTH_METHODS = ["none"]

    def query_authorization_code(self, code, client):
        # Do not consume, revoke, or lock here. Read even consumed/expired
        # codes so the authoritative exchange can detect verified replay.
        if self.server.db is None or not CODE_PATTERN.fullmatch(code):
            return None
        registration = self.server.registration
        binding = registration.binding
        if self.request.payload.data.get("resource") != binding.resource:
            return None
        row = self.server.db.execute(select(Code.redirect_uri, Code.code_challenge).where(
            Code.code_hash == sha256(code.encode("ascii")).hexdigest(),
            Code.issuer == binding.issuer, Code.client_id == client.get_client_id(),
            Code.resource == binding.resource, Code.redirect_uri == registration.redirect_uri,
        )).one_or_none()
        return CodeProof(*row) if row is not None else None

    # Never permit Authlib to create credentials or take over persistence.
    def create_authorization_response(self, redirect_uri, grant_user):
        raise NotImplementedError("Use the authenticated Telaryn consent service.")

    def create_token_response(self):
        raise NotImplementedError("Use the atomic Telaryn exchange service.")


class ProtocolValidator(AuthorizationServer):
    def __init__(self, registration: MCPCodeRegistration, db: Session | None = None):
        super().__init__(scopes_supported=sorted(READ_SCOPES))
        self.registration = registration
        self.db = db
        self.register_grant(ValidationGrant, [S256Challenge(required=True)])

    def query_client(self, client_id):
        return RegisteredClient(self.registration) if client_id == self.registration.binding.client_id else None

    def create_oauth2_request(self, request):
        if not isinstance(request, ParsedRequest):
            raise TypeError("Expected a bounded parsed OAuth request.")
        return request

    def send_signal(self, name, *args, **kwargs):
        # No request payload logging or framework signal side effects.
        return None


def validate_authorization(registration, fields):
    """Validate via Authlib before login, consent creation or any redirect."""
    validator = ProtocolValidator(registration)
    request = ParsedRequest("GET", registration.binding.issuer + "/mcp-oauth/authorize", fields)
    grant = validator.get_consent_grant(request=request)
    return grant.request.scope


def validate_token(db, registration, fields):
    """Check protocol and PKCE, then let the transaction service recheck all."""
    validator = ProtocolValidator(registration, db)
    request = ParsedRequest("POST", registration.binding.issuer + "/mcp-oauth/token", fields)
    grant = validator.get_token_grant(request)
    grant.validate_token_request()


def validate_revocation_client(registration, fields):
    """Validate the registered public client (not confidential authentication)."""
    validator = ProtocolValidator(registration)
    request = ParsedRequest("POST", registration.binding.issuer + "/mcp-oauth/revoke", fields)
    validator.authenticate_client(request, ["none"], endpoint="revocation")
