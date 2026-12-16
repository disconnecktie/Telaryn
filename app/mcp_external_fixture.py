"""Explicit synthetic-only Docker entry point; never the normal ASGI app."""
from getpass import getpass
import os
import re
import sys
from urllib.parse import urlsplit

from sqlalchemy.engine import make_url

OWNER_EMAIL = "mcp-fixture-owner@example.com"
FOREIGN_EMAIL = "mcp-fixture-foreign@example.com"
DB_NAME = "mcp_fixture"
DB_HOST = "mcp-fixture-db"
COOKIE_NAME = "__Host-telaryn_mcp_fixture"


def validate_fixture(config, environ):
    """Fail before importing the main app or connecting to any database."""
    password = environ.get("MCP_FIXTURE_DB_PASSWORD", "")
    if environ.get("MCP_FIXTURE_APPROVED") != "yes" or not re.fullmatch(r"[A-Za-z0-9]{32,128}", password):
        raise RuntimeError("Explicit fixture approval and a random alphanumeric database password are required.")
    try:
        url = make_url(config.database_url)
        valid_db = (
            url.drivername == "postgresql+psycopg" and url.username == DB_NAME
            and url.password == password and url.host == DB_HOST
            and url.port == 5432 and url.database == DB_NAME and not url.query
        )
        origin = urlsplit(config.mcp_oauth_issuer)
        callback = urlsplit(config.mcp_oauth_redirect_uri)
        valid_origin = (
            origin.scheme == "https"
            and re.fullmatch(r"mcp-test\.[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", origin.netloc)
            and config.mcp_oauth_issuer == f"https://{origin.netloc}"
            and config.frontend_origins == config.mcp_oauth_issuer
        )
        valid_callback = (
            callback.scheme == "https" and callback.netloc == "chatgpt.com"
            and not callback.query and not callback.fragment
            # This fixture does not yet implement the issuer response parameter
            # required for stable callback mode. Use the exact dedicated URI.
            and re.fullmatch(r"/connector/oauth/[A-Za-z0-9_-]{1,200}", callback.path)
        )
    except (TypeError, ValueError):
        raise RuntimeError("Invalid fixture configuration.") from None
    if not (valid_db and valid_origin and valid_callback
            and config.environment == "development"
            and config.bootstrap_user_email == OWNER_EMAIL
            and config.ai_provider == "none" and not config.openai_api_key
            and config.session_cookie_secure and config.session_cookie_name == COOKIE_NAME
            and config.mcp_oauth_dev_enabled and config.mcp_transport_dev_enabled
            and not config.mcp_audit_retention_dev_enabled
            and not config.access_request_intake_enabled):
        raise RuntimeError("Fixture configuration does not meet isolation requirements.")


def seed_synthetic(password):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect, select
    from app.db.session import engine, SessionLocal
    from app.models.user import User
    from app.models.workspace import Workspace
    from app.models.workspace_membership import WorkspaceMembership
    from app.models.project import Project
    from app.models.ticket import Ticket
    from app.models.acceptance_criterion import AcceptanceCriterion
    from app.models.subtask import Subtask
    from app.models.ticket_update_entry import TicketUpdateEntry
    from app.models.ticket_status_event import TicketStatusEvent
    from app.models.ticket_activity_event import TicketActivityEvent
    from app.services.auth import hash_password

    if not 20 <= len(password) <= 128:
        raise RuntimeError("Use a unique synthetic login password of 20–128 characters.")
    # No upgrade of an existing database, imports, or production copies.
    if inspect(engine).get_table_names():
        raise RuntimeError("Fixture seed requires a new empty database. Refusing to overwrite.")
    command.upgrade(Config("alembic.ini"), "head")
    with SessionLocal() as db:
        owner = db.scalar(select(User).where(User.email == OWNER_EMAIL))
        if owner is None or owner.password_hash is not None:
            raise RuntimeError("Unexpected fixture bootstrap identity.")
        owner.password_hash = hash_password(password)
        workspace = db.scalar(select(Workspace).where(Workspace.created_by_user_id == owner.id))
        foreign = User(email=FOREIGN_EMAIL, display_name="Synthetic foreign owner")
        db.add(foreign)
        db.flush()
        other = Workspace(name="Synthetic foreign workspace", created_by_user_id=foreign.id)
        db.add(other)
        db.flush()
        db.add(WorkspaceMembership(workspace_id=other.id, user_id=foreign.id, role="owner"))
        project = Project(workspace_id=workspace.id, name="Synthetic MCP validation",
                          description="Disposable test records only.")
        private = Project(workspace_id=workspace.id, name="Synthetic private project", ai_context_enabled=False)
        foreign_project = Project(workspace_id=other.id, name="Synthetic foreign project")
        db.add_all([project, private, foreign_project])
        db.flush()
        ticket = Ticket(workspace_id=workspace.id, project_id=project.id,
                        title="Validate the read-only connection", description="Synthetic ticket only.")
        db.add_all([ticket,
                    Ticket(workspace_id=workspace.id, project_id=private.id, title="Synthetic private parent ticket"),
                    Ticket(workspace_id=workspace.id, project_id=project.id, title="Synthetic private ticket", ai_context_enabled=False),
                    Ticket(workspace_id=other.id, project_id=foreign_project.id, title="Synthetic foreign ticket")])
        db.flush()
        db.add_all([
            AcceptanceCriterion(ticket_id=ticket.id, text="Only eligible synthetic records are returned.", sort_order=1),
            Subtask(ticket_id=ticket.id, title="Check scope and workspace isolation", sort_order=1),
            TicketUpdateEntry(ticket_id=ticket.id, content="Synthetic progress note.", actor_user_id=owner.id),
            TicketStatusEvent(ticket_id=ticket.id, from_status="ready", to_status="in_progress", actor_user_id=owner.id),
            TicketActivityEvent(ticket_id=ticket.id, event_type="ticket_created", actor_type="local_user"),
        ])
        db.commit()


def verify_seed():
    from sqlalchemy import select, text, func
    from app.db.session import SessionLocal
    from app.models.user import User
    from app.models.project import Project
    from app.models.ticket import Ticket
    from app.core.config import settings
    from app.core.diagnostics import database_migration_state

    if database_migration_state(settings.database_url) != "current":
        raise RuntimeError("Fixture migrations are not current.")
    with SessionLocal() as db:
        users = db.execute(select(User.email, User.password_hash.is_not(None))).all()
        if (set(users) != {(OWNER_EMAIL, True), (FOREIGN_EMAIL, False)}
                or db.scalar(select(func.count()).select_from(Project)) != 3
                or db.scalar(select(func.count()).select_from(Ticket)) != 4
                or tuple(db.execute(text("SELECT current_database(), current_user")).one()) != (DB_NAME, DB_NAME)):
            raise RuntimeError("Fixture database does not match the synthetic seed.")


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"seed", "serve"}:
        raise SystemExit("Usage: python -m app.mcp_external_fixture seed|serve")
    from app.core.config import settings
    validate_fixture(settings, os.environ)
    from app.api.mcp_oauth import configured_registration
    configured_registration()
    if sys.argv[1] == "seed":
        first = getpass("Unique synthetic login password: ")
        if first != getpass("Repeat synthetic login password: "):
            raise SystemExit("Passwords do not match.")
        seed_synthetic(first)
        print("Synthetic seed created. No public listener started.")
        return
    verify_seed()
    from app.main import app
    from app.api.mcp_fixture_ingress import FixtureIngress
    import uvicorn
    ingress = FixtureIngress(app, host=urlsplit(settings.mcp_oauth_issuer).netloc)
    # Container port is published only on host loopback by the separate compose.
    # Never trust arbitrary proxy chains or emit credentials in access logs.
    uvicorn.run(ingress, host="0.0.0.0", port=8000, workers=1, proxy_headers=False,
                access_log=False, server_header=False, limit_concurrency=24,
                timeout_keep_alive=3)


if __name__ == "__main__":
    main()
