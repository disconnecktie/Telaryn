"""Default-off OAuth adapter for internal MCP consent/code services.

Development and dedicated production listeners have independent activation
gates and registration. No refresh or dynamic registration is implemented.
Production deployment still requires separate operational approval.
"""
from __future__ import annotations

from html import escape
import re
import secrets
from urllib.parse import parse_qsl, urlencode, urlsplit

from authlib.oauth2.rfc6749 import OAuth2Error
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.mcp_production_config import (
    is_production_mcp_app, production_mcp_enabled, validate_production_config,
)
from app.core.time import utc_now
from app.db.session import get_db
from app.models.mcp_consent import MCPConsent
from app.services.auth import require_auth_context, require_mcp_browser_context
from app.services.mcp_authorization import MCPAccessDenied, READ_SCOPES
from app.services.mcp_codes import CHALLENGE_PATTERN, MCPCodeRegistration, MCPCodeReplay, exchange_mcp_code
from app.services.mcp_oauth_protocol import validate_authorization, validate_token, validate_revocation_client
from app.services.mcp_consent import begin_mcp_consent, decide_mcp_consent, CONSENT_LIFETIME
from app.services.mcp_grants import MCPBinding, lock_mcp_grant_subject, revoke_mcp_grant
from app.services.mcp_login_handoff import (
    begin_login_handoff, take_login_handoff, HandoffCapacity, COOKIE_NAME, HANDOFF_LIFETIME,
)

router = APIRouter(include_in_schema=False)
MAX_QUERY = 4096
MAX_FORM = 8192
MAX_RECENT_CONSENTS = 8
AUTHORIZE_FIELDS = {"response_type", "client_id", "redirect_uri", "resource",
                    "scope", "state", "code_challenge", "code_challenge_method"}
DECISION_FIELDS = {"handle", "csrf", "decision"}
TOKEN_FIELDS = {"grant_type", "client_id", "resource", "redirect_uri",
                "code", "code_verifier"}
SCOPE_LABELS = {"projects:read": "Read projects", "tickets:read": "Read tickets"}


def _origin(url):
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def configured_registration(app=None):
    """Resolve trusted registration only within its explicitly enabled listener."""
    if is_production_mcp_app(app):
        if not production_mcp_enabled(app):
            raise HTTPException(status_code=404, detail="Not found.", headers=_headers())
        try:
            validate_production_config(settings)
            issuer = settings.mcp_production_issuer
            return MCPCodeRegistration(
                MCPBinding(issuer, settings.mcp_production_client_id, issuer + "/mcp"),
                settings.mcp_production_redirect_uri,
            )
        except (RuntimeError, TypeError, ValueError):
            raise HTTPException(status_code=404, detail="Not found.", headers=_headers()) from None
    if not settings.mcp_oauth_dev_enabled or settings.environment != "development":
        raise HTTPException(status_code=404, detail="Not found.", headers=_headers())
    try:
        issuer = settings.mcp_oauth_issuer
        registration = MCPCodeRegistration(
            MCPBinding(issuer, settings.mcp_oauth_client_id, issuer + "/mcp"),
            settings.mcp_oauth_redirect_uri,
        )
        origin = _origin(issuer)
        callback = urlsplit(registration.redirect_uri)
        allowed = {value.strip() for value in settings.frontend_origins.split(",")}
        # Restrict the development fixture to canonical DNS hostnames;
        # these origins are also interpolated into CSP and redirect headers.
        hosts = (urlsplit(issuer).netloc, callback.netloc)
        if any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::[0-9]{1,5})?", host)
               for host in hosts):
            raise ValueError("Invalid development host.")
        if (issuer != origin or origin not in allowed or not settings.session_cookie_secure
                or '?' in registration.redirect_uri or _origin(registration.redirect_uri) == origin
                or urlsplit(issuer).scheme != "https"):
            raise ValueError("Invalid development adapter configuration.")
    except (TypeError, ValueError, AttributeError):
        raise HTTPException(status_code=404, detail="Not found.") from None
    return registration


def _registration(request: Request):
    """Fail closed on noncanonical request scheme or Host."""
    registration = configured_registration(request.app)
    if (request.url.scheme != "https"
            or request.headers.getlist("host") != [urlsplit(registration.binding.issuer).netloc]):
        raise HTTPException(status_code=404, detail="Not found.", headers=_headers())
    return registration


def _headers(*, form_origin=None):
    form_action = "'none'" if form_origin is None else "'self' " + form_origin
    return {
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
        "Referrer-Policy": "strict-origin" if form_origin else "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Content-Security-Policy": (
            "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
            "style-src 'unsafe-inline'; form-action " + form_action
        ),
    }


def _error(error="invalid_request", status=400):
    return JSONResponse({"error": error}, status_code=status, headers=_headers())


def _parse(raw, required, optional=frozenset()):
    """Strict singleton form/query keys, bounded UTF-8 and no bad escapes."""
    if re.search(r"%(?![0-9a-fA-F]{2})", raw):
        raise ValueError("Malformed encoding.")
    pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True,
                      encoding="utf-8", errors="strict", max_num_fields=16)
    fields = dict(pairs)
    if (len(pairs) != len(fields) or not required <= fields.keys()
            or not fields.keys() <= required | optional
            or any(not value for value in fields.values())):
        raise ValueError("Invalid fields.")
    return fields


async def _form(request: Request):
    """Read a bounded URL-encoded body without multipart or unbounded buffering."""
    if (request.scope.get("query_string")
            or request.headers.getlist("content-type") != ["application/x-www-form-urlencoded"]):
        raise HTTPException(400, "Invalid form.", headers=_headers())
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > MAX_FORM:
            raise HTTPException(413, "Request too large.", headers=_headers())
        chunks.extend(chunk)
    try:
        return chunks.decode("ascii")
    except UnicodeError:
        raise HTTPException(400, "Invalid form.", headers=_headers()) from None


def _browser(request, db):
    resolver = (require_mcp_browser_context if is_production_mcp_app(request.app)
                else require_auth_context)
    return resolver(session_token=request.cookies.get(settings.session_cookie_name), db=db)


def _consent_page(started, registration):
    view = started.view
    choices = "".join(
        f'<label><input type="radio" name="workspace_id" value="{w.id}"> '
        f'{escape(w.name)}</label>' for w in view.workspaces
    )
    permissions = "".join(f"<li>{escape(SCOPE_LABELS[scope])}</li>"
                          for scope in sorted(view.scopes))
    approve = ('<button type="submit" name="decision" value="approve">Authorize</button>'
               if choices else '<p>No eligible workspace. You can deny this request.</p>')
    # Denial uses a separate form so a selected radio is not submitted on denial.
    hidden = (f'<input type="hidden" name="handle" value="{escape(started.handle)}">'
              f'<input type="hidden" name="csrf" value="{escape(started.csrf)}">')
    body = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Connect to Telaryn</title><style>
body {{font:16px system-ui,sans-serif;max-width:40rem;margin:3rem auto;padding:1rem}}
label {{display:block;margin:.8rem 0}} button {{font:inherit;padding:.5rem 1rem}}
fieldset {{margin:1rem 0}} form {{margin:1rem 0}} code {{overflow-wrap:anywhere}}
</style></head><body><main><h1>Connect to Telaryn</h1>
<p>{'Production' if settings.environment == 'production' else 'Development'} authorization request. Registered client: <code>{escape(view.client_id)}</code></p>
<p>Resource: <code>{escape(view.resource)}</code></p>
<h2>Requested permissions</h2><ul>{permissions}</ul>
<p>Read-only access. No modification or deletion permissions.</p>
<form method="post" action="/mcp-oauth/decision">{hidden}
<fieldset><legend>Select one workspace</legend>{choices}</fieldset>{approve}</form>
<form method="post" action="/mcp-oauth/decision">{hidden}
<button type="submit" name="decision" value="deny">Deny</button></form>
<p>This request expires in five minutes.</p></main></body></html>"""
    return HTMLResponse(body, headers=_headers(form_origin=_origin(registration.redirect_uri)))


def _validated_authorization(registration, fields):
    """Revalidate both incoming and server-frozen authorization requests."""
    if not isinstance(fields, dict) or set(fields) != AUTHORIZE_FIELDS:
        raise ValueError()
    if any(not isinstance(value, str) or not value for value in fields.values()):
        raise ValueError()
    if fields["response_type"] != "code":
        raise ValueError()
    scopes = fields["scope"].split(" ")
    if len(scopes) != len(set(scopes)) or not frozenset(scopes) <= READ_SCOPES:
        raise ValueError()
    if (fields["resource"] != registration.binding.resource
            or fields["code_challenge_method"] != "S256"
            or not CHALLENGE_PATTERN.fullmatch(fields["code_challenge"])):
        raise ValueError()
    state = fields["state"]
    if (not 1 <= len(state) <= 512 or not state.isascii()
            or any(ord(c) < 33 or ord(c) == 127 for c in state)):
        raise ValueError()
    resolved = validate_authorization(registration, fields)
    if frozenset(resolved.split(" ")) != frozenset(scopes):
        raise ValueError()
    return frozenset(scopes)


def _begin_consent(db, auth, registration, fields, scopes):
    if not lock_mcp_grant_subject(db, user_id=auth.user.id):
        raise MCPAccessDenied()
    recent = db.scalar(select(func.count()).select_from(MCPConsent).where(
        MCPConsent.user_id == auth.user.id,
        MCPConsent.issued_at > utc_now() - CONSENT_LIFETIME,
    ))
    if recent >= MAX_RECENT_CONSENTS:
        raise HandoffCapacity()
    arguments = {k: v for k, v in fields.items() if k not in {"response_type", "scope"}}
    started = begin_mcp_consent(db, auth=auth, registration=registration,
                                scopes=scopes, **arguments)
    return _consent_page(started, registration)


def _login_page(started):
    # This page uses the existing JSON login endpoint, not a second password
    # authentication route. No third-party scripts or arbitrary return URL.
    nonce = secrets.token_urlsafe(24)
    handle = escape(started.handle)
    body = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in to Telaryn</title><style>
body {{font:16px system-ui,sans-serif;max-width:36rem;margin:3rem auto;padding:1rem}}
label {{display:block;margin:.8rem 0}} input {{display:block;font:inherit}}
button {{font:inherit;padding:.5rem 1rem}} </style></head><body><main>
<h1>Sign in required</h1><p>Sign in to Telaryn to continue this read-only connection.
You will choose a workspace on the next page.</p>
<form id="login" method="post" action="/auth/login">
<label>Email <input id="email" type="email" autocomplete="username" maxlength="320" required></label>
<label>Password <input id="password" type="password" autocomplete="current-password" maxlength="1024" required></label>
<button type="submit">Sign in and continue</button></form>
<p id="status" role="status"></p><noscript>JavaScript is required to sign in here. Restart authorization after signing in to Telaryn.</noscript>
<form id="resume" method="post" action="/mcp-oauth/resume">
<input type="hidden" name="handle" value="{handle}"></form>
<script nonce="{nonce}">
document.querySelector('#login').addEventListener('submit', async event => {{
  event.preventDefault();
  const button = event.target.querySelector('button');
  const status = document.querySelector('#status');
  const password = document.querySelector('#password');
  button.disabled = true;
  status.textContent = 'Signing in...';
  try {{
    const response = await fetch('/auth/login', {{
      method: 'POST', credentials: 'same-origin', redirect: 'error',
      headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify({{email: document.querySelector('#email').value, password: password.value}})
    }});
    password.value = '';
    if (response.ok) {{
      document.querySelector('#resume').requestSubmit();
      return;
    }}
    status.textContent = 'Sign in failed. Check your credentials or restart the connection.';
  }} catch {{
    password.value = '';
    status.textContent = 'Sign in failed. Restart the connection.';
  }}
  button.disabled = false;
}});
</script></main></body></html>"""
    headers = _headers()
    headers["Referrer-Policy"] = "strict-origin"
    headers["Content-Security-Policy"] = (
        "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
        "style-src 'unsafe-inline'; form-action 'self'; connect-src 'self'; "
        f"script-src 'nonce-{nonce}'"
    )
    response = HTMLResponse(body, headers=headers)
    response.set_cookie(COOKIE_NAME, started.browser_secret,
                        max_age=int(HANDOFF_LIFETIME.total_seconds()),
                        secure=True, httponly=True, samesite="strict", path="/")
    return response


@router.get("/mcp-oauth/authorize")
def authorize(request: Request, db: Session = Depends(get_db),
              registration: MCPCodeRegistration = Depends(_registration)):
    raw = request.scope.get("query_string", b"")
    try:
        if len(raw) > MAX_QUERY:
            raise ValueError()
        fields = _parse(raw.decode("ascii"), AUTHORIZE_FIELDS, {"ui_locales"})
        locale = fields.pop("ui_locales", None)
        if locale is not None and not re.fullmatch(r"[A-Za-z0-9 -]{1,128}", locale):
            raise ValueError()
        scopes = _validated_authorization(registration, fields)
    except (ValueError, UnicodeError, OAuth2Error):
        return _error()
    try:
        auth = _browser(request, db)
    except HTTPException:
        try:
            started = begin_login_handoff(db, registration=registration, fields=fields)
            response = _login_page(started)
            db.commit()
            return response
        except HandoffCapacity:
            db.rollback()
            return _error("temporarily_unavailable", 429)
        except MCPAccessDenied:
            db.rollback()
            return _error()
    try:
        page = _begin_consent(db, auth, registration, fields, scopes)
        db.commit()
        return page
    except HandoffCapacity:
        db.rollback()
        return _error("temporarily_unavailable", 429)
    except MCPAccessDenied:
        db.rollback()
        return _error()


@router.post("/mcp-oauth/resume")
def resume(request: Request, db: Session = Depends(get_db),
           registration: MCPCodeRegistration = Depends(_registration),
           raw: str = Depends(_form)):
    if request.headers.getlist("origin") != [registration.binding.issuer]:
        return _error("invalid_request", 403)
    try:
        fields = _parse(raw, {"handle"})
        auth = _browser(request, db)
        frozen = take_login_handoff(db, auth=auth, registration=registration,
                                    handle=fields["handle"],
                                    browser_secret=request.cookies.get(COOKIE_NAME))
        scopes = _validated_authorization(registration, frozen)
        page = _begin_consent(db, auth, registration, frozen, scopes)
        page.delete_cookie(COOKIE_NAME, path="/", secure=True, httponly=True, samesite="strict")
        db.commit()
        return page
    except HTTPException:
        db.rollback()
        return _error("invalid_request", 401)
    except HandoffCapacity:
        db.rollback()
        return _error("temporarily_unavailable", 429)
    except (MCPAccessDenied, ValueError, OAuth2Error):
        db.rollback()
        return _error()


@router.post("/mcp-oauth/decision")
def decision(request: Request, db: Session = Depends(get_db),
             registration: MCPCodeRegistration = Depends(_registration),
             raw: str = Depends(_form)):
    if request.headers.getlist("origin") != [registration.binding.issuer]:
        return _error("invalid_request", 403)
    try:
        fields = _parse(raw, DECISION_FIELDS, {"workspace_id"})
        value = fields.pop("workspace_id", None)
        if value is not None and not re.fullmatch(r"[1-9][0-9]{0,9}", value):
            raise ValueError()
        auth = _browser(request, db)
        result = decide_mcp_consent(db, auth=auth, registration=registration,
                                    workspace_id=int(value) if value else None, **fields)
        params = {"state": result.state}
        if result.code is not None:
            params["code"] = result.code
        else:
            params["error"] = result.error
        response = RedirectResponse(result.redirect_uri + "?" + urlencode(params),
                                    status_code=303, headers=_headers())
        db.commit()
        return response
    except HTTPException:
        db.rollback()
        return _error("invalid_request", 401)
    except (MCPAccessDenied, ValueError):
        db.rollback()
        return _error()


@router.post("/mcp-oauth/token")
def token(request: Request, db: Session = Depends(get_db),
          registration: MCPCodeRegistration = Depends(_registration),
          raw: str = Depends(_form)):
    # The configured client is public (PKCE only); no browser or Basic auth.
    if (request.headers.get("authorization") is not None
            or request.cookies or request.headers.get("origin") is not None):
        return _error()
    try:
        fields = _parse(raw, TOKEN_FIELDS)
        if fields["grant_type"] != "authorization_code":
            return _error("unsupported_grant_type")
        validate_token(db, registration, fields)
        fields.pop("grant_type")
        grant, access_token = exchange_mcp_code(db, registration=registration, **fields)
        response = JSONResponse({
            "access_token": access_token, "token_type": "Bearer",
            "expires_in": int((grant.expires_at - grant.issued_at).total_seconds()),
            "scope": grant.scopes,
        }, headers=_headers())
        db.commit()
        return response
    except ValueError:
        db.rollback()
        return _error()
    except OAuth2Error as error:
        db.rollback()
        # Do not expose library descriptions, raw values or redirect targets.
        return _error("invalid_client" if error.error == "invalid_client" else "invalid_grant")
    except MCPCodeReplay:
        # Replay is a successful security mutation but a failed token request.
        # The dedicated request transaction must commit before returning denial.
        db.commit()
        return _error("invalid_grant")
    except MCPAccessDenied:
        db.rollback()
        return _error("invalid_grant")


@router.post("/mcp-oauth/revoke")
def revoke(request: Request, db: Session = Depends(get_db),
           registration: MCPCodeRegistration = Depends(_registration),
           raw: str = Depends(_form)):
    """Revoke one access token; unknown/malformed/already revoked is success."""
    if (request.headers.get("authorization") is not None
            or request.cookies or request.headers.get("origin") is not None):
        return _error()
    try:
        fields = _parse(raw, {"client_id", "token"}, {"token_type_hint"})
        validate_revocation_client(registration, fields)
        if len(fields["token"]) > 2048 or len(fields.get("token_type_hint", "")) > 128:
            return _error()
        # A hint is advisory; the sole implemented credential type is access_token.
        revoke_mcp_grant(db, token=fields["token"], binding=registration.binding)
        db.commit()
        return Response(status_code=200, headers=_headers())
    except OAuth2Error:
        db.rollback()
        return _error("invalid_client")
    except ValueError:
        db.rollback()
        return _error()


@router.get("/.well-known/oauth-authorization-server")
def metadata(registration: MCPCodeRegistration = Depends(_registration)):
    """Development authorization-server discovery only; no MCP resource claim."""
    issuer = registration.binding.issuer
    return JSONResponse({
        "issuer": issuer,
        "authorization_endpoint": issuer + "/mcp-oauth/authorize",
        "token_endpoint": issuer + "/mcp-oauth/token",
        "revocation_endpoint": issuer + "/mcp-oauth/revoke",
        "revocation_endpoint_auth_methods_supported": ["none"],
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code"],
        "token_endpoint_auth_methods_supported": ["none"],
        "code_challenge_methods_supported": ["S256"],
        "scopes_supported": sorted(READ_SCOPES),
    }, headers=_headers())
