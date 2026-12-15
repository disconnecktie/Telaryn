"""Disposable verification for MCP child reads and inherited ticket privacy."""
from dataclasses import replace

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.core.time import utc_now
from app.db.base import Base
from app.models.acceptance_criterion import AcceptanceCriterion
from app.models.mcp_grant import MCPGrant
from app.models.project import Project
from app.models.subtask import Subtask, SubtaskStatus
from app.models.ticket import Ticket
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.mcp_authorization import MCPAccessDenied, PROJECT_READ, TICKET_READ
from app.services.mcp_grants import MCPBinding, issue_mcp_grant, revoke_mcp_grant
from app.services import mcp_ticket_child_reads as reads
from app.services import mcp_ticket_reads as tickets

BINDING = MCPBinding("https://auth.example.test/", "child-read-test", "https://mcp.example.test/mcp")
REFS = {letter: f"TKT-{letter*4}-{letter*4}-{letter*4}" for letter in "ABCDEFGHJK"}


@pytest.fixture
def store(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "children.db"))
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            user = User(email="child-reader@example.com", display_name="Reader")
            db.add(user)
            db.flush()
            alpha = Workspace(name="Alpha", created_by_user_id=user.id)
            bravo = Workspace(name="Bravo", created_by_user_id=user.id)
            db.add_all([alpha, bravo])
            db.flush()
            db.add_all([WorkspaceMembership(user_id=user.id, workspace_id=w.id, role="owner")
                        for w in (alpha, bravo)])
            db.flush()
            public = Project(workspace_id=alpha.id, name="Public")
            private = Project(workspace_id=alpha.id, name="Private", ai_context_enabled=False)
            archived = Project(workspace_id=alpha.id, name="Archived", archived_at=utc_now())
            foreign = Project(workspace_id=bravo.id, name="Foreign")
            db.add_all([public, private, archived, foreign])
            db.flush()
            for letter, workspace, parent, enabled in (
                ("A", alpha, public.id, True),
                ("B", alpha, public.id, False),
                ("C", alpha, private.id, True),
                ("D", bravo, foreign.id, True),
                ("E", alpha, archived.id, True),
                ("F", alpha, foreign.id, True),
                ("G", alpha, None, True),
                ("H", alpha, None, False),
                ("J", alpha, None, True),  # authorized empty ticket
            ):
                ticket = Ticket(workspace_id=workspace.id, project_id=parent,
                                public_id=REFS[letter], title=f"Ticket {letter}",
                                ai_context_enabled=enabled)
                db.add(ticket)
                db.flush()
                if letter == "J":
                    continue
                db.add_all([
                    AcceptanceCriterion(ticket_id=ticket.id, reference_number=1,
                                        text=f"Criterion {letter}", completed=True, sort_order=9),
                    Subtask(ticket_id=ticket.id, reference_number=1, title=f"Subtask {letter}",
                            status=SubtaskStatus.DONE, sort_order=9),
                ])
                if letter == "A":
                    for number, sort_order in ((3, 1), (1000, 2)):
                        db.add_all([
                            AcceptanceCriterion(ticket_id=ticket.id, reference_number=number,
                                                text="x"*2501, deferred=True,
                                                deferred_reason="r"*2501, sort_order=sort_order),
                            Subtask(ticket_id=ticket.id, reference_number=number, title="Deferred task",
                                    description="x"*2501, status=SubtaskStatus.DEFERRED,
                                    deferred_reason="r"*2501, sort_order=sort_order),
                        ])
            db.flush()
            grant, token = issue_mcp_grant(db, user_id=user.id, workspace_id=alpha.id,
                scopes=frozenset({TICKET_READ}), binding=BINDING)
            _, projects = issue_mcp_grant(db, user_id=user.id, workspace_id=alpha.id,
                scopes=frozenset({PROJECT_READ}), binding=BINDING)
            _, other = issue_mcp_grant(db, user_id=user.id, workspace_id=bravo.id,
                scopes=frozenset({TICKET_READ}), binding=BINDING)
            ids = user.id, alpha.id, grant.id
            db.commit()
        yield engine, ids, token, projects, other
    finally:
        engine.dispose()


@pytest.fixture(params=["AC", "ST"])
def kind(request):
    return request.param


def child_ref(letter, kind, number):
    return f"{REFS[letter]}-{kind}-{number:03d}"


def listing(db, token, kind, letter="A", **kwargs):
    fn = reads.list_mcp_acceptance_criteria if kind == "AC" else reads.list_mcp_subtasks
    return fn(db, **(dict(token=token, binding=BINDING, ticket_reference=REFS[letter]) | kwargs))


def detail(db, token, kind, letter="A", number=1, **kwargs):
    fn = reads.get_mcp_acceptance_criterion if kind == "AC" else reads.get_mcp_subtask
    return fn(db, **(dict(token=token, binding=BINDING, ticket_reference=REFS[letter],
                         public_reference=child_ref(letter, kind, number)) | kwargs))


def items(page, kind):
    return page.acceptance_criteria if kind == "AC" else page.subtasks


def refs(page, kind):
    return [item.public_reference for item in items(page, kind)]


def test_projection_and_context_bounds(store, kind):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        page = listing(db, token, kind)
        assert page.ticket_reference == REFS["A"]
        assert page.next_cursor is None
        assert refs(page, kind) == [child_ref("A", kind, n) for n in (1, 3, 1000)]
        assert set(page.model_dump()) == {"ticket_reference", "next_cursor",
                                        "acceptance_criteria" if kind == "AC" else "subtasks"}
        first, deferred, _ = items(page, kind)
        assert first == detail(db, token, kind)
        assert first.sort_order == 9 and deferred.sort_order == 1
        assert deferred.deferred_reason == "r"*2000
        assert first.deferred_reason is None and first.truncated_fields == ()
        if kind == "AC":
            assert first.completed and not first.deferred and deferred.deferred and not deferred.completed
            assert deferred.text == "x"*2000
            assert deferred.truncated_fields == ("text", "deferred_reason")
            assert set(first.model_dump()) == {"public_reference", "text", "completed", "deferred",
                                               "deferred_reason", "sort_order", "truncated_fields"}
        else:
            assert first.status == SubtaskStatus.DONE and deferred.status == SubtaskStatus.DEFERRED
            assert first.description is None and deferred.description == "x"*2000
            assert deferred.truncated_fields == ("description", "deferred_reason")
            assert set(first.model_dump()) == {"public_reference", "title", "description", "status",
                                               "deferred_reason", "sort_order", "truncated_fields"}
        assert not db.new and not db.dirty and not db.deleted


def test_numeric_pagination_stable_across_display_reorder(store, kind):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        first = listing(db, token, kind, limit=1)
        assert refs(first, kind) == [child_ref("A", kind, 1)]
        assert first.next_cursor == child_ref("A", kind, 1)
        model = AcceptanceCriterion if kind == "AC" else Subtask
        db.execute(update(model).where(model.reference_number == 3).values(sort_order=99))
        db.commit()
        second = listing(db, token, kind, limit=1, cursor=first.next_cursor)
        assert refs(second, kind) == [child_ref("A", kind, 3)]
        last = listing(db, token, kind, limit=1, cursor=second.next_cursor)
        assert refs(last, kind) == [child_ref("A", kind, 1000)] and last.next_cursor is None
        assert refs(listing(db, token, kind, cursor=child_ref("A", kind, 2)), kind) == [
            child_ref("A", kind, 3), child_ref("A", kind, 1000)]
        assert refs(listing(db, token, kind, cursor=child_ref("A", kind, 1000)), kind) == []


@pytest.mark.parametrize("letter", list("BCDEFHK"))
def test_hidden_parent_indistinguishable(store, kind, letter):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        with pytest.raises(tickets.MCPTicketNotFound, match="^Ticket not found[.]$"):
            listing(db, token, kind, letter)
        with pytest.raises(reads.MCPChildNotFound, match="^Child not found[.]$"):
            detail(db, token, kind, letter)


def test_empty_authorized_and_missing_child(store, kind):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        page = listing(db, token, kind, "J")
        assert items(page, kind) == () and page.next_cursor is None
        with pytest.raises(reads.MCPChildNotFound, match="^Child not found[.]$"):
            detail(db, token, kind, "J")
        with pytest.raises(reads.MCPChildNotFound, match="^Child not found[.]$"):
            detail(db, token, kind, number=2)


def test_archive_unassigned_and_other_workspace(store, kind):
    engine, _, token, _, other = store
    with Session(engine) as db:
        assert refs(listing(db, token, kind, "E", include_archived=True), kind) == [child_ref("E", kind, 1)]
        assert detail(db, token, kind, "E", include_archived=True).public_reference == child_ref("E", kind, 1)
        assert refs(listing(db, token, kind, "G"), kind) == [child_ref("G", kind, 1)]
        assert refs(listing(db, other, kind, "D"), kind) == [child_ref("D", kind, 1)]
        for letter in "BCFH":
            with pytest.raises(tickets.MCPTicketNotFound):
                listing(db, token, kind, letter, include_archived=True)
        db.execute(update(Project).where(Project.name == "Archived").values(ai_context_enabled=False))
        db.commit()
        with pytest.raises(tickets.MCPTicketNotFound):
            listing(db, token, kind, "E", include_archived=True)


@pytest.mark.parametrize("condition", ["scope", "revoked", "expired", "disabled", "membership", "binding"])
def test_current_grant_required(store, kind, condition):
    engine, (user_id, alpha, grant_id), token, projects, _ = store
    binding = BINDING
    with Session(engine) as db:
        if condition == "scope":
            token = projects
        elif condition == "revoked":
            revoke_mcp_grant(db, token=token, binding=BINDING)
        elif condition == "expired":
            db.execute(update(MCPGrant).where(MCPGrant.id == grant_id).values(expires_at=utc_now()))
        elif condition == "disabled":
            db.get(User, user_id).account_status = "disabled"
        elif condition == "membership":
            member = db.scalar(select(WorkspaceMembership).where(
                WorkspaceMembership.user_id == user_id, WorkspaceMembership.workspace_id == alpha))
            db.delete(member)
        else:
            binding = replace(BINDING, resource="https://wrong.example.test/mcp")
        db.commit()
    with Session(engine) as db:
        with pytest.raises(MCPAccessDenied):
            listing(db, token, kind, binding=binding)
        with pytest.raises(MCPAccessDenied):
            detail(db, token, kind, binding=binding)


def test_invalid_inputs(store, kind):
    engine, _, token, _, _ = store
    other_kind = "ST" if kind == "AC" else "AC"
    with Session(engine) as db:
        for kwargs in ({"limit": 0}, {"limit": 21}, {"limit": True}, {"limit": 1.5},
                       {"include_archived": 1}, {"ticket_reference": "TKT-001"},
                       {"cursor": child_ref("B", kind, 1)}, {"cursor": child_ref("A", other_kind, 1)},
                       {"cursor": True}, {"cursor": child_ref("A", kind, 0)},
                       {"cursor": child_ref("A", kind, 2147483648)},
                       {"cursor": f"{REFS['A']}-{kind}-0001"}):
            with pytest.raises(tickets.MCPTicketInputError):
                listing(db, token, kind, **kwargs)
        for value in (None, True, "AC-001", child_ref("B", kind, 1),
                      child_ref("A", other_kind, 1), child_ref("A", kind, 0)):
            with pytest.raises(tickets.MCPTicketInputError):
                detail(db, token, kind, public_reference=value)


@pytest.mark.parametrize("change", ["grant", "ticket", "parent"])
def test_same_statement_rechecks_after_verification(store, kind, monkeypatch, change):
    engine, (_, _, grant_id), token, _, _ = store
    original = tickets.verify_mcp_grant

    def change_after_verification(db, **kwargs):
        principal = original(db, **kwargs)
        if change == "grant":
            db.execute(update(MCPGrant).where(MCPGrant.id == grant_id).values(revoked_at=utc_now()))
        elif change == "ticket":
            db.execute(update(Ticket).where(Ticket.public_id == REFS["A"]).values(ai_context_enabled=False))
        else:
            db.execute(update(Project).where(Project.name == "Public").values(ai_context_enabled=False))
        return principal

    monkeypatch.setattr(tickets, "verify_mcp_grant", change_after_verification)
    with Session(engine) as db:
        with pytest.raises(tickets.MCPTicketNotFound):
            listing(db, token, kind)
        db.rollback()
        with pytest.raises(reads.MCPChildNotFound):
            detail(db, token, kind)
        db.rollback()
