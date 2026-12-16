"""Disposable credential-bound ticket read integration tests."""
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.core.time import utc_now
from app.db.base import Base
from app.models.mcp_grant import MCPGrant
from app.models.project import Project
from app.models.ticket import Ticket, TicketStatus
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.mcp_authorization import MCPAccessDenied, PROJECT_READ, TICKET_READ
from app.services.mcp_grants import MCPBinding, issue_mcp_grant, revoke_mcp_grant
from app.services import mcp_ticket_reads as reads
from app.services.workspaces import workspace_ticket_statement

BINDING = MCPBinding("https://auth.example.test/", "ticket-read-test", "https://mcp.example.test/mcp")
REFS = {letter: f"TKT-{letter*4}-{letter*4}-{letter*4}" for letter in "ABCDEFGHJK"}
PROJECTS = {letter: f"PRJ-{letter*4}-{letter*4}-{letter*4}" for letter in "ABCDE"}
VISIBLE = [REFS[k] for k in "AEJ"]


@pytest.fixture
def store(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "tickets.db"))
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            user = User(email="ticket-reader@example.com", display_name="Reader")
            db.add(user)
            db.flush()
            alpha = Workspace(name="Alpha", created_by_user_id=user.id)
            bravo = Workspace(name="Bravo", created_by_user_id=user.id)
            db.add_all([alpha, bravo])
            db.flush()
            db.add_all([WorkspaceMembership(user_id=user.id, workspace_id=w.id, role="owner")
                        for w in (alpha, bravo)])
            db.flush()
            parents = {}
            for letter, workspace, enabled, archived in (
                ("A", alpha, True, False), ("B", alpha, False, False),
                ("C", bravo, True, False), ("D", alpha, True, True),
            ):
                parent = Project(workspace_id=workspace.id, public_id=PROJECTS[letter],
                                 name=f"Parent {letter}", ai_context_enabled=enabled,
                                 archived_at=utc_now() if archived else None,
                                 description="Never disclose parent description")
                db.add(parent)
                parents[letter] = parent
            db.flush()
            for letter, workspace, parent, enabled in (
                ("A", alpha, "A", True),
                ("B", alpha, "A", False),
                ("C", alpha, "B", True),
                ("D", bravo, "C", True),
                ("E", alpha, None, True),
                ("F", alpha, "D", True),
                ("G", alpha, "C", True),  # inconsistent foreign parent
                ("H", alpha, None, False),
                ("J", alpha, "A", True),
            ):
                db.add(Ticket(workspace_id=workspace.id,
                              project_id=parents[parent].id if parent else None,
                              public_id=REFS[letter], title=f"Ticket {letter}",
                              description="x"*2501 if letter == "A" else None,
                              status=TicketStatus.DONE if letter == "J" else TicketStatus.READY,
                              ai_context_enabled=enabled))
            db.flush()
            grant, token = issue_mcp_grant(db, user_id=user.id, workspace_id=alpha.id,
                scopes=frozenset({TICKET_READ}), binding=BINDING)
            _, other = issue_mcp_grant(db, user_id=user.id, workspace_id=bravo.id,
                scopes=frozenset({TICKET_READ}), binding=BINDING)
            _, projects = issue_mcp_grant(db, user_id=user.id, workspace_id=alpha.id,
                scopes=frozenset({PROJECT_READ}), binding=BINDING)
            ids = user.id, alpha.id, grant.id
            db.commit()
        yield engine, ids, token, other, projects
    finally:
        engine.dispose()


def list_tickets(db, token, **kwargs):
    return reads.list_mcp_tickets(db, **(dict(token=token, binding=BINDING) | kwargs))


def get_ticket(db, token, reference, **kwargs):
    return reads.get_mcp_ticket(db, **(dict(token=token, binding=BINDING,
                                          public_reference=reference) | kwargs))


def refs(page):
    return [item.public_reference for item in page.tickets]


def test_workspace_parent_and_ticket_privacy(store):
    engine, (_, alpha, _), token, other, _ = store
    with Session(engine) as db:
        page = list_tickets(db, token)
        assert refs(page) == VISIBLE and page.next_cursor is None
        other_page = list_tickets(db, other)
        assert refs(other_page) == [REFS["D"]]
        assert page.tickets[0].display_reference == other_page.tickets[0].display_reference == "TKT-001"
        for item in page.tickets:
            number = db.scalar(select(Ticket.workspace_ticket_number).where(Ticket.public_id == item.public_reference))
            assert item.display_reference == f"TKT-{number:03d}"
        assert page.tickets[0].project_reference == PROJECTS["A"]
        assert page.tickets[1].project_reference is None
        assert not page.tickets[1].project_archived
        assert set(page.model_dump()) == {"tickets", "next_cursor"}
        assert set(page.tickets[0].model_dump()) == {
            "public_reference", "display_reference", "title", "status", "priority", "ticket_type",
            "project_reference", "project_archived",
        }
        assert len(db.scalars(workspace_ticket_statement(alpha)).all()) == 8
        assert not db.new and not db.dirty and not db.deleted


def test_keyset_and_filters(store):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        first = list_tickets(db, token, limit=1)
        assert refs(first) == [REFS["A"]] and first.next_cursor == REFS["A"]
        second = list_tickets(db, token, cursor=first.next_cursor, limit=1)
        assert refs(second) == [REFS["E"]] and second.next_cursor == REFS["E"]
        last = list_tickets(db, token, cursor=second.next_cursor, limit=1)
        assert refs(last) == [REFS["J"]] and last.next_cursor is None
        assert refs(list_tickets(db, token, cursor=REFS["B"])) == VISIBLE[1:]
        assert refs(list_tickets(db, token, cursor=REFS["J"])) == []
        assert refs(list_tickets(db, token, project_reference=PROJECTS["A"])) == [REFS["A"], REFS["J"]]
        assert refs(list_tickets(db, token, status="done")) == [REFS["J"]]
        assert refs(list_tickets(db, token, project_reference=PROJECTS["A"], status="ready")) == [REFS["A"]]
        for letter in "BCDE":
            assert refs(list_tickets(db, token, project_reference=PROJECTS[letter])) == []


def test_archive_opt_in_does_not_override_privacy(store):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        assert refs(list_tickets(db, token, include_archived=True)) == [
            REFS[k] for k in "AEFJ"]
        assert get_ticket(db, token, REFS["F"], include_archived=True).project_archived
        db.execute(update(Project).where(Project.public_id == PROJECTS["D"]).values(ai_context_enabled=False))
        db.commit()
        assert refs(list_tickets(db, token, include_archived=True)) == VISIBLE
        with pytest.raises(reads.MCPTicketNotFound):
            get_ticket(db, token, REFS["F"], include_archived=True)


def test_detail_bounds_and_projection(store):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        detail = get_ticket(db, token, REFS["A"])
        assert detail.title == "Ticket A" and detail.status == TicketStatus.READY
        assert detail.display_reference == "TKT-001"
        assert detail.description == "x"*2000
        assert detail.truncated_fields == ("description",)
        assert set(detail.model_dump()) == {
            "public_reference", "display_reference", "title", "status", "priority", "ticket_type",
            "project_reference", "project_archived", "description", "truncated_fields",
        }
        assert "Never disclose" not in detail.model_dump_json()
        unassigned = get_ticket(db, token, REFS["E"])
        assert unassigned.description is None and unassigned.truncated_fields == ()


@pytest.mark.parametrize("letter", list("BCDFGHK"))
def test_hidden_and_missing_detail_indistinguishable(store, letter):
    engine, _, token, _, _ = store
    with Session(engine) as db, pytest.raises(reads.MCPTicketNotFound, match="^Ticket not found[.]$"):
        get_ticket(db, token, REFS[letter])


@pytest.mark.parametrize("condition", ["scope", "revoked", "expired", "disabled", "role",
                                       "membership", "binding", "token"])
def test_current_grant_required_for_every_read(store, condition):
    engine, (user_id, alpha, grant_id), token, _, projects = store
    binding = BINDING
    with Session(engine) as db:
        assert refs(list_tickets(db, token)) == VISIBLE
        if condition == "scope":
            token = projects
        elif condition == "revoked":
            revoke_mcp_grant(db, token=token, binding=BINDING)
        elif condition == "expired":
            grant = db.get(MCPGrant, grant_id)
            grant.issued_at = utc_now() - timedelta(minutes=20)
            grant.expires_at = utc_now() - timedelta(minutes=1)
        elif condition == "disabled":
            db.get(User, user_id).account_status = "disabled"
        elif condition in {"role", "membership"}:
            member = db.scalar(select(WorkspaceMembership).where(
                WorkspaceMembership.user_id == user_id, WorkspaceMembership.workspace_id == alpha))
            if condition == "role":
                member.role = "member"
            else:
                db.delete(member)
        elif condition == "binding":
            binding = replace(BINDING, resource="https://wrong.example.test/mcp")
        else:
            token = "not-a-credential"
        db.commit()
    with Session(engine) as db:
        with pytest.raises(MCPAccessDenied):
            list_tickets(db, token, binding=binding)
        with pytest.raises(MCPAccessDenied):
            get_ticket(db, token, REFS["A"], binding=binding)


@pytest.mark.parametrize("kwargs", [
    {"limit": 0}, {"limit": 51}, {"limit": True}, {"limit": 1.5},
    {"cursor": "TKT-001"}, {"cursor": True}, {"include_archived": 1},
    {"project_reference": "PRJ-001"}, {"project_reference": True},
    {"status": "unknown"}, {"status": True},
])
def test_invalid_list_inputs(store, kwargs):
    engine, _, token, _, _ = store
    with Session(engine) as db, pytest.raises(reads.MCPTicketInputError):
        list_tickets(db, token, **kwargs)


def test_invalid_detail_inputs(store):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        for reference in ("TKT-001", 1, None, PROJECTS["A"], "TKT-AAAA-AAAA-AAA!"):
            with pytest.raises(reads.MCPTicketInputError):
                get_ticket(db, token, reference)


def test_live_ticket_and_parent_changes(store):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        db.execute(update(Ticket).where(Ticket.public_id == REFS["E"]).values(ai_context_enabled=False))
        db.execute(update(Project).where(Project.public_id == PROJECTS["A"]).values(ai_context_enabled=False))
        db.commit()
        assert refs(list_tickets(db, token)) == []
        for letter in "AEJ":
            with pytest.raises(reads.MCPTicketNotFound):
                get_ticket(db, token, REFS[letter])


@pytest.mark.parametrize("change", ["grant", "ticket", "parent"])
def test_data_statement_rechecks_after_verification(store, monkeypatch, change):
    engine, (_, _, grant_id), token, _, _ = store
    original = reads.verify_mcp_grant

    def change_after_verification(db, **kwargs):
        principal = original(db, **kwargs)
        if change == "grant":
            db.execute(update(MCPGrant).where(MCPGrant.id == grant_id).values(revoked_at=utc_now()))
        elif change == "ticket":
            db.execute(update(Ticket).where(Ticket.public_id == REFS["A"]).values(ai_context_enabled=False))
        else:
            db.execute(update(Project).where(Project.public_id == PROJECTS["A"]).values(ai_context_enabled=False))
        return principal

    monkeypatch.setattr(reads, "verify_mcp_grant", change_after_verification)
    with Session(engine) as db:
        assert REFS["A"] not in refs(list_tickets(db, token))
        db.rollback()
        with pytest.raises(reads.MCPTicketNotFound):
            get_ticket(db, token, REFS["A"])
        db.rollback()
