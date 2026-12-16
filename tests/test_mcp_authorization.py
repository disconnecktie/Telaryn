"""Exercise the future MCP authorization boundary with isolated application rows."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import app.models  # noqa: F401 - register relationships
from app.db.base import Base
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.mcp_authorization import (
    MCPAccessDenied,
    PROJECT_READ,
    READ_SCOPES,
    TICKET_READ,
    require_mcp_read_access,
)


@pytest.fixture
def memberships():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        a = User(email="mcp-alpha@example.com", display_name="Synthetic Alpha")
        b = User(email="mcp-bravo@example.com", display_name="Synthetic Bravo")
        db.add_all([a, b])
        db.flush()
        alpha = Workspace(name="Synthetic Alpha", created_by_user_id=a.id)
        bravo = Workspace(name="Synthetic Bravo", created_by_user_id=b.id)
        db.add_all([alpha, bravo])
        db.flush()
        first = WorkspaceMembership(user_id=a.id, workspace_id=alpha.id, role="owner")
        second = WorkspaceMembership(user_id=b.id, workspace_id=bravo.id, role="owner")
        db.add_all([first, second])
        db.commit()
        yield db, a, b, alpha, bravo, first
    engine.dispose()


def resolve(db, user, workspace, **overrides):
    args = {
        "user_id": user.id,
        "workspace_id": workspace.id,
        "granted_scopes": READ_SCOPES,
        "required_scope": TICKET_READ,
    }
    return require_mcp_read_access(db, **(args | overrides))


def test_explicit_workspace_and_scope(memberships):
    db, a, b, alpha, bravo, _ = memberships
    principal = resolve(db, a, alpha)
    assert principal.user_id == a.id
    assert principal.workspace_id == alpha.id
    assert principal.role == "owner"
    assert principal.scopes == READ_SCOPES
    assert resolve(db, b, bravo).workspace_id == bravo.id
    assert resolve(db, a, alpha, granted_scopes=frozenset({PROJECT_READ}),
                   required_scope=PROJECT_READ).scopes == frozenset({PROJECT_READ})


def test_foreign_workspace_is_not_resolved(memberships):
    db, a, b, alpha, bravo, _ = memberships
    for user, workspace in ((a, bravo), (b, alpha)):
        with pytest.raises(MCPAccessDenied, match="^MCP access denied.$"):
            resolve(db, user, workspace)


def test_multiple_memberships_never_choose_default_workspace(memberships):
    db, a, _, alpha, bravo, _ = memberships
    db.add(WorkspaceMembership(user_id=a.id, workspace_id=bravo.id, role="owner"))
    db.commit()
    assert resolve(db, a, alpha).workspace_id == alpha.id
    assert resolve(db, a, bravo).workspace_id == bravo.id
    with pytest.raises(MCPAccessDenied):
        resolve(db, a, alpha, workspace_id=None)


@pytest.mark.parametrize("overrides", [
    {"workspace_id": None}, {"workspace_id": 0}, {"workspace_id": True},
    {"workspace_id": 999999}, {"user_id": None}, {"user_id": True},
    {"user_id": 999999}, {"granted_scopes": frozenset()},
    {"granted_scopes": frozenset({PROJECT_READ})},
    {"granted_scopes": READ_SCOPES | {"tickets:write"}},
    {"granted_scopes": READ_SCOPES | {"unknown:read"}},
    {"granted_scopes": set(READ_SCOPES)},
    {"required_scope": "tickets:write"}, {"required_scope": None},
])
def test_invalid_or_excessive_binding_fails_closed(memberships, overrides):
    db, a, _, alpha, _, _ = memberships
    with pytest.raises(MCPAccessDenied, match="^MCP access denied.$"):
        resolve(db, a, alpha, **overrides)


@pytest.mark.parametrize("change", ["disabled", "removed", "role_changed"])
def test_current_account_and_membership_rechecked(memberships, change):
    db, a, _, alpha, _, first = memberships
    assert resolve(db, a, alpha).workspace_id == alpha.id
    # Commit a change in another transaction; the original identity map may
    # still contain the old membership or user object.
    user_id, workspace_id, member_id = a.id, alpha.id, first.id
    db.commit()
    with Session(db.get_bind()) as other:
        if change == "disabled":
            other.get(User, user_id).account_status = "disabled"
        elif change == "removed":
            other.delete(other.get(WorkspaceMembership, member_id))
        else:
            other.get(WorkspaceMembership, member_id).role = "unrecognized"
        other.commit()
    db.rollback()
    with pytest.raises(MCPAccessDenied):
        require_mcp_read_access(db, user_id=user_id, workspace_id=workspace_id,
                                granted_scopes=READ_SCOPES, required_scope=TICKET_READ)


def test_production_pilot_requires_exact_pair_and_current_membership(memberships, monkeypatch):
    from app.core.config import settings

    db, a, b, alpha, bravo, first = memberships
    db.add(WorkspaceMembership(user_id=a.id, workspace_id=bravo.id, role="owner"))
    db.add(WorkspaceMembership(user_id=b.id, workspace_id=alpha.id, role="owner"))
    db.commit()
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "mcp_production_pilot_pairs", ())
    with pytest.raises(MCPAccessDenied):
        resolve(db, a, alpha)

    monkeypatch.setattr(settings, "mcp_production_pilot_pairs",
                        ((a.id, alpha.id), (b.id, bravo.id)))
    assert resolve(db, a, alpha).workspace_id == alpha.id
    assert resolve(db, b, bravo).workspace_id == bravo.id
    for user, workspace in ((a, bravo), (b, alpha)):
        with pytest.raises(MCPAccessDenied):
            resolve(db, user, workspace)

    first.role = "member"
    db.commit()
    with pytest.raises(MCPAccessDenied):
        resolve(db, a, alpha)


@pytest.mark.parametrize("environment", ["staging", "test", "Production", "prod"])
def test_unrecognized_environment_never_enables_pilot(memberships, monkeypatch, environment):
    from app.core.config import settings

    db, a, _, alpha, _, _ = memberships
    monkeypatch.setattr(settings, "environment", environment)
    monkeypatch.setattr(settings, "mcp_production_pilot_pairs", ((a.id, alpha.id),))
    with pytest.raises(MCPAccessDenied):
        resolve(db, a, alpha)


def test_production_pilot_removal_blocks_issuance_verification_and_guarded_reads(memberships, monkeypatch):
    from sqlalchemy import select
    from app.core.config import settings
    from app.services.mcp_grants import (
        MCPBinding, issue_mcp_grant, live_mcp_read_predicate, verify_mcp_grant,
    )

    db, a, _, alpha, _, _ = memberships
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "mcp_production_pilot_pairs", ((a.id, alpha.id),))
    binding = MCPBinding("https://pilot.example.test", "pilot", "https://pilot.example.test/mcp")
    _, token = issue_mcp_grant(db, user_id=a.id, workspace_id=alpha.id,
                               scopes=READ_SCOPES, binding=binding)
    db.commit()
    principal = verify_mcp_grant(db, token=token, binding=binding, required_scope=TICKET_READ)
    assert db.scalar(select(live_mcp_read_predicate(token=token, binding=binding, principal=principal)))
    monkeypatch.setattr(settings, "mcp_production_pilot_pairs", ())
    with pytest.raises(MCPAccessDenied):
        verify_mcp_grant(db, token=token, binding=binding, required_scope=TICKET_READ)
    assert not db.scalar(select(live_mcp_read_predicate(token=token, binding=binding, principal=principal)))
    with pytest.raises(MCPAccessDenied):
        issue_mcp_grant(db, user_id=a.id, workspace_id=alpha.id,
                        scopes=READ_SCOPES, binding=binding)
    db.rollback()
