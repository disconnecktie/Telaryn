"""Bounded scheduling, rollback and cross-instance coordination on SQLite."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.core.time import utc_now
from app.db.base import Base
from app.models.mcp_grant import MCPGrant
from app.models.mcp_login_handoff import MCPLoginHandoff, MCPLoginHandoffLimit
from app.models.mcp_maintenance_state import MCPMaintenanceState
from app.models.mcp_security_event import MCPSecurityEvent
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services import mcp_maintenance_worker as worker
from app.services.mcp_authorization import READ_SCOPES
from app.services.mcp_grants import MCPBinding, issue_mcp_grant
from app.services.mcp_retention import MCPCleanupResult, RETENTION_GRACE

BINDING = MCPBinding("https://auth.example.test/", "maintenance-test", "https://mcp.example.test/mcp")


@pytest.fixture
def store(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "maintenance.db"))
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False)
    now = utc_now()
    clock = [now]
    monkeypatch.setattr(worker, "utc_now", lambda: clock[0])
    monkeypatch.setattr("app.services.mcp_retention.utc_now", lambda: clock[0])
    monkeypatch.setattr(worker, "SessionLocal", sessions)
    monkeypatch.setattr(worker.settings, "environment", "development")
    monkeypatch.setattr(worker.settings, "mcp_maintenance_dev_enabled", True)
    monkeypatch.setattr(worker.settings, "mcp_audit_retention_dev_enabled", False)
    monkeypatch.setattr(worker.settings, "mcp_maintenance_interval_seconds", 60)
    monkeypatch.setattr(worker.settings, "mcp_maintenance_batch_size", 1)
    try:
        with sessions() as db:
            db.add(MCPMaintenanceState(id=1, next_due_at=now, last_user_id=0))
            db.add(MCPLoginHandoffLimit(id=1))
            ids = []
            for name in ("alpha", "bravo"):
                user = User(email=f"{name}-maintenance@example.com", display_name=name)
                db.add(user)
                db.flush()
                workspace = Workspace(name=name, created_by_user_id=user.id)
                db.add(workspace)
                db.flush()
                db.add(WorkspaceMembership(user_id=user.id, workspace_id=workspace.id, role="owner"))
                db.flush()
                ids.append(user.id)
                for _ in range(2):
                    grant, _ = issue_mcp_grant(db, user_id=user.id, workspace_id=workspace.id,
                                                scopes=READ_SCOPES, binding=BINDING)
                    grant.expires_at = now - RETENTION_GRACE
                    grant.issued_at = grant.expires_at - timedelta(minutes=15)
                issue_mcp_grant(db, user_id=user.id, workspace_id=workspace.id,
                                scopes=READ_SCOPES, binding=BINDING)
            for i, expiry in enumerate((now - timedelta(seconds=1), now + timedelta(minutes=5))):
                db.add(MCPLoginHandoff(handle_hash=str(i)*64, browser_hash=str(i+2)*64,
                    request_json="{}", issuer=BINDING.issuer,
                    issued_at=now - timedelta(minutes=5), expires_at=expiry))
            db.commit()
        yield sessions, clock, ids
    finally:
        engine.dispose()


def count(db, model, *filters):
    return db.scalar(select(func.count()).select_from(model).where(*filters))


def test_round_robin_and_due_gate(store):
    sessions, clock, ids = store
    result = worker.run_maintenance_tick()
    assert result == worker.MaintenanceResult(MCPCleanupResult(grants=1), 1)
    assert worker.run_maintenance_tick() is None
    with sessions() as db:
        assert db.get(MCPMaintenanceState, 1).last_user_id == ids[0]
        assert db.get(MCPMaintenanceState, 1).next_due_at == clock[0] + timedelta(seconds=60)
        assert count(db, MCPGrant, MCPGrant.user_id == ids[0]) == 2
        assert count(db, MCPGrant, MCPGrant.user_id == ids[1]) == 3
        assert count(db, MCPLoginHandoff) == 1
    for subject in (ids[1], ids[0], ids[1]):
        clock[0] += timedelta(seconds=60)
        result = worker.run_maintenance_tick()
        assert result.credentials.grants == 1
        with sessions() as db:
            assert db.get(MCPMaintenanceState, 1).last_user_id == subject
    clock[0] += timedelta(seconds=60)
    assert worker.run_maintenance_tick().credentials == MCPCleanupResult()
    with sessions() as db:
        assert count(db, MCPGrant) == 2
        assert count(db, MCPSecurityEvent, MCPSecurityEvent.event == "credential_cleanup") == 4
        assert count(db, MCPLoginHandoff) == 1


def test_concurrent_instances_only_one_commits_due_batch(store):
    sessions, _, _ = store
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: worker.run_maintenance_tick(), range(2)))
    assert sum(result is not None for result in results) == 1
    with sessions() as db:
        assert count(db, MCPGrant) == 5
        assert count(db, MCPSecurityEvent, MCPSecurityEvent.event == "credential_cleanup") == 1
        assert count(db, MCPLoginHandoff) == 1


def test_rollback_releases_schedule_and_restores_credentials_and_audit(store, monkeypatch):
    sessions, clock, _ = store
    with sessions() as db:
        db.delete(db.get(MCPLoginHandoffLimit, 1))
        db.commit()
    with pytest.raises(RuntimeError, match="capacity lock"):
        worker.run_maintenance_tick()
    with sessions() as db:
        state = db.get(MCPMaintenanceState, 1)
        assert state.next_due_at == clock[0] and state.last_user_id == 0
        assert count(db, MCPGrant) == 6
        assert count(db, MCPLoginHandoff) == 2
        assert count(db, MCPSecurityEvent, MCPSecurityEvent.event == "credential_cleanup") == 0
        db.add(MCPLoginHandoffLimit(id=1))
        db.commit()
    assert worker.run_maintenance_tick() == worker.MaintenanceResult(MCPCleanupResult(grants=1), 1)


@pytest.mark.parametrize("environment,enabled", [("development", False), ("production", True), ("staging", True)])
def test_disabled_worker_never_opens_database(monkeypatch, environment, enabled):
    monkeypatch.setattr(worker.settings, "environment", environment)
    monkeypatch.setattr(worker.settings, "mcp_maintenance_dev_enabled", enabled)
    def fail():
        raise AssertionError("Disabled worker opened a database session.")
    monkeypatch.setattr(worker, "SessionLocal", fail)
    assert worker.run_maintenance_tick() is None
    asyncio.run(worker.run_mcp_maintenance_worker(asyncio.Event()))


def test_missing_schedule_fails_closed(store):
    sessions, _, _ = store
    with sessions() as db:
        db.delete(db.get(MCPMaintenanceState, 1))
        db.commit()
    with pytest.raises(RuntimeError, match="maintenance schedule"):
        worker.run_maintenance_tick()
    with sessions() as db:
        assert count(db, MCPGrant) == 6
        assert count(db, MCPLoginHandoff) == 2


@pytest.mark.parametrize("interval,batch", [(9, 1), (3601, 1), (60, 0), (60, 101)])
def test_invalid_config_rejected(store, interval, batch):
    sessions, _, _ = store
    with sessions() as db, pytest.raises(ValueError):
        worker._run_due_batch(db, interval_seconds=interval, batch_size=batch)


def test_worker_recovers_and_stops_without_logging_raw_failure(monkeypatch):
    monkeypatch.setattr(worker.settings, "environment", "development")
    monkeypatch.setattr(worker.settings, "mcp_maintenance_dev_enabled", True)
    # Short wait is test-only; real settings enforce minimum ten seconds.
    monkeypatch.setattr(worker.settings, "mcp_maintenance_interval_seconds", 0.001)
    calls, events = [], []

    async def exercise():
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()

        def tick():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("synthetic-sensitive-message")
            loop.call_soon_threadsafe(stop.set)

        monkeypatch.setattr(worker, "run_maintenance_tick", tick)
        monkeypatch.setattr(worker, "log_diagnostic_event", lambda *a, **k: events.append((a, k)))
        await asyncio.wait_for(worker.run_mcp_maintenance_worker(stop), timeout=3)

    asyncio.run(exercise())
    assert len(calls) == 2
    assert len(events) == 1 and events[0][0] == ("mcp_maintenance_failed",)
    assert events[0][1]["exception_type"] == "RuntimeError"
    assert "synthetic-sensitive-message" not in repr(events)


def test_maintenance_migration_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ATLAS_BOOTSTRAP_USER_EMAIL", "maintenance-migration@example.com")
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    url = "sqlite:///" + str(tmp_path / "migration.db")
    config.set_main_option("sqlalchemy.url", url)
    script = ScriptDirectory.from_config(config)
    # Maintenance must remain in the single migration lineage, but later
    # additive migrations should not invalidate this historical round-trip.
    heads = script.get_heads()
    assert len(heads) == 1
    maintenance_revision = "b55e137c9a26"
    assert script.get_revision(maintenance_revision).down_revision == "a54e137c9a25"
    assert maintenance_revision in {revision.revision for revision in
                                   script.walk_revisions(base="base", head=heads[0])}
    command.upgrade(config, "a54e137c9a25")
    engine = create_engine(url)
    sessions = sessionmaker(bind=engine)
    try:
        assert "mcp_maintenance_state" not in inspect(engine).get_table_names()
        command.upgrade(config, "head")
        with sessions() as db:
            state = db.get(MCPMaintenanceState, 1)
            assert state.last_user_id == 0 and state.next_due_at < utc_now()
        command.downgrade(config, "a54e137c9a25")
        assert "mcp_maintenance_state" not in inspect(engine).get_table_names()
        assert "mcp_security_events" in inspect(engine).get_table_names()
        command.upgrade(config, "head")
        with sessions() as db:
            assert db.get(MCPMaintenanceState, 1).last_user_id == 0
    finally:
        engine.dispose()


def test_audit_expiration_is_separate_opt_in(store, monkeypatch):
    sessions, clock, ids = store
    with sessions() as db:
        db.add(MCPSecurityEvent(event="read_tool", actor_kind="public_client",
                                subject_user_id=ids[0], affected_count=1,
                                created_at=clock[0] - timedelta(days=91)))
        db.commit()
    assert worker.run_maintenance_tick().audit_events == 0
    with sessions() as db:
        assert count(db, MCPSecurityEvent, MCPSecurityEvent.event == "read_tool") == 1
    monkeypatch.setattr(worker.settings, "mcp_audit_retention_dev_enabled", True)
    clock[0] += timedelta(seconds=60)
    assert worker.run_maintenance_tick().audit_events == 1
    with sessions() as db:
        assert count(db, MCPSecurityEvent, MCPSecurityEvent.event == "read_tool") == 0


def test_audit_cleanup_rolls_back_with_maintenance(store, monkeypatch):
    sessions, clock, ids = store
    monkeypatch.setattr(worker.settings, "mcp_audit_retention_dev_enabled", True)
    with sessions() as db:
        db.add(MCPSecurityEvent(event="read_tool", actor_kind="public_client",
                                subject_user_id=ids[0], affected_count=1,
                                created_at=clock[0] - timedelta(days=91)))
        db.commit()
    original = worker.cleanup_mcp_security_events

    def fail_after_delete(db):
        assert original(db) == 1
        raise RuntimeError("synthetic rollback")

    monkeypatch.setattr(worker, "cleanup_mcp_security_events", fail_after_delete)
    with pytest.raises(RuntimeError, match="synthetic rollback"):
        worker.run_maintenance_tick()
    with sessions() as db:
        assert count(db, MCPSecurityEvent, MCPSecurityEvent.event == "read_tool") == 1
        assert count(db, MCPGrant) == 6
        assert db.get(MCPMaintenanceState, 1).next_due_at == clock[0]


def test_concurrent_audit_expiration_claimed_once(store, monkeypatch):
    sessions, clock, ids = store
    monkeypatch.setattr(worker.settings, "mcp_audit_retention_dev_enabled", True)
    with sessions() as db:
        db.add(MCPSecurityEvent(event="read_tool", actor_kind="public_client",
                                subject_user_id=ids[0], affected_count=1,
                                created_at=clock[0] - timedelta(days=91)))
        db.commit()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: worker.run_maintenance_tick(), range(2)))
    completed = [result for result in results if result is not None]
    assert len(completed) == 1 and completed[0].audit_events == 1


def test_production_maintenance_is_dedicated_and_preserves_audit(store, monkeypatch):
    from fastapi import FastAPI
    from app.core.mcp_production_config import PRODUCTION_APP_MARKER

    sessions, clock, ids = store
    monkeypatch.setattr(worker.settings, "environment", "production")
    monkeypatch.setattr(worker.settings, "mcp_production_enabled", True)
    monkeypatch.setattr(worker.settings, "mcp_production_maintenance_enabled", True)
    monkeypatch.setattr(worker.settings, "mcp_audit_retention_dev_enabled", True)
    normal = FastAPI()
    dedicated = FastAPI()
    dedicated.state.mcp_production_marker = PRODUCTION_APP_MARKER
    with sessions() as db:
        db.add(MCPSecurityEvent(event="read_tool", actor_kind="public_client",
                                subject_user_id=ids[0], affected_count=1,
                                created_at=clock[0] - timedelta(days=91)))
        db.commit()
    assert worker.run_maintenance_tick() is None
    assert worker.run_production_maintenance_tick(normal, sessions) is None
    monkeypatch.setattr(worker.settings, "mcp_production_maintenance_enabled", False)
    assert worker.run_production_maintenance_tick(dedicated, sessions) is None
    monkeypatch.setattr(worker.settings, "mcp_production_maintenance_enabled", True)
    assert worker.run_production_maintenance_tick(dedicated, sessions) == worker.MaintenanceResult(
        MCPCleanupResult(grants=1), 1)
    with sessions() as db:
        assert count(db, MCPSecurityEvent, MCPSecurityEvent.event == "read_tool") == 1
    monkeypatch.setattr(worker.settings, "mcp_production_enabled", False)
    assert worker.run_production_maintenance_tick(dedicated, sessions) is None
