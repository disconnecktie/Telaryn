"""Dedicated, default-off production-mode MCP entry point.

Run only behind an approved private ingress; never publish this origin port.
No normal application routes or AI/background review workers are installed.
"""
from contextlib import asynccontextmanager
import argparse
import asyncio
import logging
from urllib.parse import urlsplit

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

import app.models  # noqa: F401 - register all ORM relationships
from app.core.config import settings
from app.core.mcp_production_config import (
    PRODUCTION_APP_MARKER, PRODUCTION_COOKIE, validate_production_config,
)
from app.core.diagnostics import configure_diagnostics, log_diagnostic_event
from app.db.session import SessionLocal, get_db
from app.schemas.auth import LoginRequest
from app.api.mcp_fixture_ingress import ProductionIngress
from app.api.mcp_oauth import router as oauth_router, configured_registration, _headers, _registration
from app.api.mcp_transport import install_mcp_transport, mcp_transport_lifespan
from app.services.auth import authenticate_user, create_auth_session
from app.services.mcp_authorization import (
    MCPAccessDenied, PROJECT_READ, READ_SCOPES, require_mcp_read_access,
)
from app.services.mcp_resource_limits import mcp_session_factory
from app.services.mcp_maintenance_worker import (
    production_maintenance_enabled, run_production_maintenance_worker,
)
from app.services.mcp_grants import lock_mcp_grant_subject, revoke_mcp_grants_for_subject


def verify_current_schema(factory):
    """Read-only migration alignment check using the bounded OAuth pool."""
    try:
        expected = set(ScriptDirectory.from_config(Config("alembic.ini")).get_heads())
        with factory() as db:
            current = set(MigrationContext.configure(db.connection()).get_current_heads())
        if not expected or current != expected:
            raise RuntimeError()
    except Exception:
        raise RuntimeError("Production MCP database is unavailable or migrations are not current.") from None


@asynccontextmanager
async def lifespan(app):
    validate_production_config(settings)
    configured_registration(app)
    with mcp_session_factory(SessionLocal) as factory:
        verify_current_schema(factory)
        app.state.oauth_session_factory = factory
        try:
            async with mcp_transport_lifespan(app):
                if app.state.mcp_transport is None:
                    raise RuntimeError("Production MCP transport failed to initialize.")
                stop = asyncio.Event()
                worker = None
                if production_maintenance_enabled(app):
                    worker = asyncio.create_task(run_production_maintenance_worker(stop, app, factory))
                try:
                    yield
                finally:
                    stop.set()
                    if worker is not None:
                        await worker
        finally:
            app.state.oauth_session_factory = None


def create_production_app():
    validate_production_config(settings)
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=False)
    app.state.mcp_production_marker = PRODUCTION_APP_MARKER
    app.state.oauth_session_factory = None

    def oauth_db():
        factory = app.state.oauth_session_factory
        if factory is None:
            raise HTTPException(503, "Service unavailable.")
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = oauth_db

    @app.exception_handler(RequestValidationError)
    async def invalid_input(_request, _error):
        return JSONResponse({"detail": "Invalid request."}, status_code=400, headers=_headers())

    @app.middleware("http")
    async def safe_response(request: Request, call_next):
        try:
            response = await call_next(request)
        except Exception as error:
            log_diagnostic_event("mcp_production_request_failed", level=logging.ERROR,
                                 exception_type=type(error).__name__)
            response = JSONResponse({"detail": "MCP request failed."}, status_code=500)
        # Do not overwrite CSP nonce/form policies supplied by OAuth pages.
        for key, value in _headers().items():
            response.headers.setdefault(key, value)
        return response

    @app.post("/auth/login", include_in_schema=False)
    def login(request: Request, payload: LoginRequest, db: Session = Depends(get_db)):
        registration = _registration(request)
        if request.headers.getlist("origin") != [registration.binding.issuer]:
            raise HTTPException(403, "Request origin is not allowed.")
        user = authenticate_user(db, str(payload.email), payload.password)
        eligible_workspace = None
        if user is not None:
            for user_id, workspace_id in settings.mcp_production_pilot_pairs:
                if user_id != user.id:
                    continue
                try:
                    require_mcp_read_access(db, user_id=user.id, workspace_id=workspace_id,
                                            granted_scopes=READ_SCOPES, required_scope=PROJECT_READ)
                except MCPAccessDenied:
                    continue
                eligible_workspace = workspace_id
                break
        if eligible_workspace is None:
            raise HTTPException(401, "Invalid email or password.")
        _, raw = create_auth_session(db, user, workspace_id=eligible_workspace, mcp_browser=True)
        db.commit()
        response = JSONResponse({"status": "authenticated"}, headers=_headers())
        response.set_cookie(PRODUCTION_COOKIE, raw, max_age=600, httponly=True,
                            secure=True, samesite="lax", path="/")
        return response

    app.include_router(oauth_router)
    install_mcp_transport(app)
    return ProductionIngress(app, host=urlsplit(settings.mcp_production_issuer).netloc)


def revoke_subject_offline(factory, *, user_id, listener_stopped):
    """Operator-only transaction; caller must stop all listeners and drain requests.

    Revokes all MCP grants, pending consent and unconsumed codes for the
    exact subject, not ordinary browser sessions or workspace membership.
    The confirmation is an operator assertion, not a network/process check.
    """
    if listener_stopped is not True or type(user_id) is not int or user_id <= 0:
        raise ValueError("Explicit offline revocation confirmation and positive subject ID required.")
    with factory() as db:
        try:
            if not lock_mcp_grant_subject(db, user_id=user_id):
                raise ValueError("Subject not found.")
            count = revoke_mcp_grants_for_subject(db, user_id=user_id)
            db.commit()
            return count
        except Exception:
            db.rollback()
            raise


def main():
    import uvicorn

    parser = argparse.ArgumentParser(description="Dedicated Telaryn MCP production listener")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve")
    revoke = commands.add_parser("revoke-subject")
    revoke.add_argument("--user-id", required=True, type=int)
    revoke.add_argument("--confirm-listener-stopped", action="store_true", required=True)
    args = parser.parse_args()
    validate_production_config(settings)
    configure_diagnostics(level=settings.log_level, output=settings.log_format,
                          environment=settings.environment)
    if args.command == "revoke-subject":
        try:
            with mcp_session_factory(SessionLocal) as factory:
                verify_current_schema(factory)
                count = revoke_subject_offline(factory, user_id=args.user_id,
                                               listener_stopped=args.confirm_listener_stopped)
        except Exception:
            raise SystemExit("MCP subject revocation failed; keep the listener stopped.") from None
        print(f"MCP subject invalidated; grants marked revoked: {count}.")
        return
    # The deployment must isolate this port from public/direct-origin access.
    # TCP probes only; no generic health or application routes are exposed.
    uvicorn.run(create_production_app(), host="0.0.0.0", port=8000, workers=1,
                proxy_headers=False, access_log=False, server_header=False,
                limit_concurrency=24, timeout_keep_alive=3)


if __name__ == "__main__":
    main()
