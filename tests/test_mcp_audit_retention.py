"""Audit expiration keeps unknown and recent events, with bounded deletes."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.db.base import Base
from app.models.mcp_security_event import MCPSecurityEvent
from app.services import mcp_retention as retention

NOW = datetime(2026, 12, 15, tzinfo=timezone.utc)


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(retention, "utc_now", lambda: NOW)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def add(db, event, age):
    row = MCPSecurityEvent(event=event, actor_kind="internal", subject_user_id=1,
                           affected_count=1, created_at=NOW - age)
    db.add(row)
    db.flush()
    return row.id


def remaining(db):
    return set(db.scalars(select(MCPSecurityEvent.id)))


def test_expiration_respects_category_boundary_and_unknown_events(db):
    tool = retention.TOOL_AUDIT_RETENTION
    lifecycle = retention.LIFECYCLE_AUDIT_RETENTION
    expected = {
        add(db, "read_tool", tool),
        add(db, "read_tool", tool - timedelta(seconds=1)),
        add(db, "grant_revoked", lifecycle),
        add(db, "grant_revoked", tool + timedelta(days=1)),
        add(db, "unreviewed_event", lifecycle + timedelta(days=1)),
    }
    add(db, "read_tool", tool + timedelta(seconds=1))
    add(db, "grant_revoked", lifecycle + timedelta(seconds=1))
    assert retention.cleanup_mcp_security_events(db) == 2
    assert remaining(db) == expected
    assert retention.cleanup_mcp_security_events(db) == 0


def test_expiration_bounded_oldest_first(db):
    first = add(db, "read_tool", timedelta(days=100))
    second = add(db, "read_tool", timedelta(days=100))
    third = add(db, "read_tool", timedelta(days=91))
    assert retention.cleanup_mcp_security_events(db, batch_size=1) == 1
    assert remaining(db) == {second, third}
    assert retention.cleanup_mcp_security_events(db, batch_size=2) == 2
    assert not remaining(db)


@pytest.mark.parametrize("size", [0, -1, 501, True, "1"])
def test_invalid_batch_fails_closed(db, size):
    old = add(db, "read_tool", timedelta(days=100))
    with pytest.raises(ValueError):
        retention.cleanup_mcp_security_events(db, batch_size=size)
    assert remaining(db) == {old}
