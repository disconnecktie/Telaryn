"""Audit schema migration and strict metadata-only writer boundary."""
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import create_engine, inspect, select, func
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.db.base import Base
from app.models.mcp_security_event import MCPSecurityEvent
from app.models.user import User
from app.services.mcp_security_audit import (
    ActorKind, SecurityEvent, ReadToolName, ReadToolOutcome, record_mcp_security_event,
)


@pytest.mark.parametrize("overrides", [
    {"event": "unreviewed"},
    {"actor_kind": "unverified"},
    {"subject_user_id": True},
    {"affected_count": -1},
    {"client_id": "contains whitespace"},
    {"actor_kind": ActorKind.PUBLIC_CLIENT, "actor_user_id": 1, "client_id": "public"},
])
def test_audit_writer_rejects_unapproved_metadata(overrides):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            args = dict(event=SecurityEvent.SUBJECT_INVALIDATED,
                        actor_kind=ActorKind.INTERNAL, subject_user_id=1)
            with pytest.raises(ValueError):
                record_mcp_security_event(db, **(args | overrides))
            assert db.scalar(select(func.count()).select_from(MCPSecurityEvent)) == 0
    finally:
        engine.dispose()


def test_audit_migration_additive_and_explicit_downgrade(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ATLAS_BOOTSTRAP_USER_EMAIL", "audit-migration@example.com")
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    url = "sqlite:///" + str(tmp_path / "audit.db")
    config.set_main_option("sqlalchemy.url", url)
    assert ScriptDirectory.from_config(config).get_revision("a54e137c9a25").down_revision == "f53e137c9a24"
    command.upgrade(config, "f53e137c9a24")
    engine = create_engine(url)
    try:
        assert "mcp_security_events" not in inspect(engine).get_table_names()
        with Session(engine) as db:
            user_id = db.scalar(select(User.id))
        command.upgrade(config, "head")
        with Session(engine) as db:
            record_mcp_security_event(db, event=SecurityEvent.SUBJECT_INVALIDATED,
                                      actor_kind=ActorKind.INTERNAL, subject_user_id=user_id)
            db.commit()
        with Session(engine) as db:
            assert db.scalar(select(MCPSecurityEvent)).subject_user_id == user_id
        command.downgrade(config, "f53e137c9a24")
        tables = inspect(engine).get_table_names()
        assert "mcp_security_events" not in tables
        assert "mcp_grants" in tables and "mcp_login_handoffs" in tables
        with Session(engine) as db:
            assert db.get(User, user_id) is not None
        command.upgrade(config, "head")
        with Session(engine) as db:
            assert db.scalar(select(func.count()).select_from(MCPSecurityEvent)) == 0
    finally:
        engine.dispose()


@pytest.mark.parametrize("overrides", [
    {"tool_name": "telaryn_list_projects"}, {"tool_outcome": "success"},
    {"grant_id": None}, {"workspace_id": None}, {"actor_kind": ActorKind.INTERNAL},
    {"affected_count": 2}, {"consent_id": 1}, {"event": SecurityEvent.GRANT_ISSUED},
])
def test_tool_audit_requires_closed_metadata(overrides):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            args = dict(event=SecurityEvent.READ_TOOL, actor_kind=ActorKind.PUBLIC_CLIENT,
                        subject_user_id=1, workspace_id=2, grant_id=3, client_id="public",
                        tool_name=ReadToolName.LIST_PROJECTS, tool_outcome=ReadToolOutcome.SUCCESS)
            with pytest.raises(ValueError):
                record_mcp_security_event(db, **(args | overrides))
            assert db.scalar(select(func.count()).select_from(MCPSecurityEvent)) == 0
    finally:
        engine.dispose()


def test_tool_audit_migration_preserves_existing_events(tmp_path, monkeypatch):
    from sqlalchemy import text
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ATLAS_BOOTSTRAP_USER_EMAIL", "tool-audit-migration@example.com")
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    url = "sqlite:///" + str(tmp_path / "tool-audit.db")
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "b55e137c9a26")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO mcp_security_events "
                              "(event, actor_kind, subject_user_id, affected_count, created_at) "
                              "VALUES ('subject_invalidated', 'internal', 1, 1, '2026-01-01 00:00:00')"))
        command.upgrade(config, "head")
        with Session(engine) as db:
            old = db.scalar(select(MCPSecurityEvent))
            assert old.event == "subject_invalidated"
            assert old.tool_name is None and old.tool_outcome is None
            record_mcp_security_event(db, event=SecurityEvent.READ_TOOL,
                                      actor_kind=ActorKind.PUBLIC_CLIENT, subject_user_id=1,
                                      workspace_id=2, grant_id=3, client_id="public",
                                      tool_name=ReadToolName.LIST_PROJECTS,
                                      tool_outcome=ReadToolOutcome.SUCCESS)
            db.commit()
        with Session(engine) as db:
            row = db.scalar(select(MCPSecurityEvent).where(MCPSecurityEvent.event == "read_tool"))
            assert row.tool_name == "telaryn_list_projects" and row.tool_outcome == "success"
        command.downgrade(config, "b55e137c9a26")
        assert "tool_name" not in {c["name"] for c in inspect(engine).get_columns("mcp_security_events")}
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM mcp_security_events")).scalar_one() == 2
    finally:
        engine.dispose()
