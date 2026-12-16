"""Explicit production MCP listener configuration, independent of development."""
import re
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url

from app.core.config import settings

PRODUCTION_COOKIE = "__Host-telaryn_mcp_session"
# Internal application identity, not a request header or client-controlled field.
PRODUCTION_APP_MARKER = object()
HOST_PATTERN = re.compile(r"mcp\.(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


def is_production_mcp_app(app):
    return getattr(getattr(app, "state", None), "mcp_production_marker", None) is PRODUCTION_APP_MARKER


def production_mcp_enabled(app):
    return (is_production_mcp_app(app) and settings.environment == "production"
            and settings.mcp_production_enabled)


def validate_production_config(config):
    """Reject unsafe configuration without emitting credentials or URLs."""
    try:
        url = make_url(config.database_url)
        issuer = urlsplit(config.mcp_production_issuer)
        callback = urlsplit(config.mcp_production_redirect_uri)
        valid_db = (
            url.drivername == "postgresql+psycopg" and bool(url.host)
            and bool(url.database) and bool(url.username)
            and url.query.get("sslmode") == "verify-full"
            and set(url.query) <= {"sslmode", "sslrootcert"}
        )
        valid_registration = (
            issuer.scheme == "https" and HOST_PATTERN.fullmatch(issuer.netloc)
            and len(issuer.netloc) <= 253
            and config.mcp_production_issuer == "https://" + issuer.netloc
            and config.frontend_origins == config.mcp_production_issuer
            and re.fullmatch(r"[A-Za-z0-9._~-]{1,200}", config.mcp_production_client_id)
            and callback.scheme == "https" and callback.netloc == "chatgpt.com"
            and not callback.query and not callback.fragment
            and re.fullmatch(r"/connector/oauth/[A-Za-z0-9_-]{1,200}", callback.path)
            and config.mcp_production_redirect_uri == "https://chatgpt.com" + callback.path
        )
        valid = (
            config.environment == "production" and config.mcp_production_enabled
            and bool(config.mcp_production_pilot_pairs)
            and not any((config.mcp_oauth_dev_enabled, config.mcp_transport_dev_enabled,
                         config.mcp_maintenance_dev_enabled, config.mcp_audit_retention_dev_enabled))
            and not any((config.mcp_oauth_issuer, config.mcp_oauth_client_id,
                         config.mcp_oauth_redirect_uri))
            and config.session_cookie_secure and config.session_cookie_name == PRODUCTION_COOKIE
            and config.auth_provider == "local"
            and config.ai_provider == "none" and not config.openai_api_key
            and not config.access_request_intake_enabled
            and valid_db and valid_registration
        )
    except Exception:
        raise RuntimeError("Invalid production MCP listener configuration.") from None
    if not valid:
        raise RuntimeError("Invalid production MCP listener configuration.")
