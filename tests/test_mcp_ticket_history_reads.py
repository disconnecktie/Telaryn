"""Exercise bounded history projection and current MCP ticket authorization."""
from datetime import datetime, timedelta, timezone
from dataclasses import replace

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.core.time import utc_now
from app.db.base import Base
from app.models.mcp_grant import MCPGrant
from app.models.project import Project
from app.models.ticket import Ticket
from app.models.ticket_activity_event import TicketActivityEvent
from app.models.ticket_status_event import TicketStatusEvent
from app.models.ticket_update_attachment import TicketUpdateAttachment
from app.models.ticket_update_entry import TicketUpdateEntry
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.mcp_authorization import MCPAccessDenied, PROJECT_READ, TICKET_READ
from app.services.mcp_grants import MCPBinding, issue_mcp_grant, revoke_mcp_grant
from app.services import mcp_ticket_history_reads as reads
from app.services import mcp_ticket_reads as tickets

BINDING = MCPBinding("https://auth.example.test/", "history-read-test", "https://mcp.example.test/mcp")
REFS = {letter: f"TKT-{letter*4}-{letter*4}-{letter*4}" for letter in "ABCDEFGHJK"}
STAMP = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
MARKER = "PRIVATE-HISTORY-MARKER"
FUNCTIONS = {
    "updates": reads.list_mcp_ticket_updates,
    "status": reads.list_mcp_ticket_status_history,
    "activity": reads.list_mcp_ticket_activity_history,
}


def add_history(db, ticket_id, stamp, *, variant=0):
    entry = TicketUpdateEntry(ticket_id=ticket_id, content="x"*2501 if variant == 1 else f"Note {variant}",
                              created_at=stamp, imported=True, imported_author=MARKER)
    db.add(entry)
    db.flush()
    db.add_all([
        TicketUpdateAttachment(update_entry_id=entry.id, original_filename=MARKER,
                               storage_key=f"{MARKER}-{entry.id}", size_bytes=12),
        TicketStatusEvent(ticket_id=ticket_id, created_at=stamp, imported=True,
                          imported_author=MARKER, note=MARKER,
                          from_status="ready" if variant != 1 else MARKER, to_status="done"),
        TicketActivityEvent(ticket_id=ticket_id, created_at=stamp, imported=True,
                            actor_id=MARKER, actor_type=MARKER, source_actor_type=MARKER,
                            event_type="ticket_created" if variant != 1 else MARKER,
                            field_name="title" if variant != 1 else MARKER,
                            previous_value={"private": MARKER, "id": 123},
                            new_value={"project_id": 42, "private": MARKER}, note=MARKER),
    ])


@pytest.fixture
def store(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "history.db"))
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            user = User(email="history-reader@example.com", display_name="Reader")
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
                ("A", alpha, public.id, True), ("B", alpha, public.id, False),
                ("C", alpha, private.id, True), ("D", bravo, foreign.id, True),
                ("E", alpha, archived.id, True), ("F", alpha, foreign.id, True),
                ("G", alpha, None, True), ("H", alpha, None, False),
                ("J", alpha, None, True),
            ):
                ticket = Ticket(workspace_id=workspace.id, project_id=parent,
                                public_id=REFS[letter], title=f"Ticket {letter}",
                                ai_context_enabled=enabled)
                db.add(ticket)
                db.flush()
                if letter == "J":
                    continue
                add_history(db, ticket.id, STAMP - timedelta(days=1))
                if letter == "A":
                    add_history(db, ticket.id, STAMP, variant=1)
                    add_history(db, ticket.id, STAMP, variant=2)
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


@pytest.fixture(params=["updates", "status", "activity"])
def kind(request):
    return request.param


def listing(db, token, kind, letter="A", **kwargs):
    return FUNCTIONS[kind](db, **(dict(token=token, binding=BINDING,
                                    ticket_reference=REFS[letter]) | kwargs))


def test_projection_and_redaction(store, kind):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        page = listing(db, token, kind)
        assert len(page.items) == 3 and page.next_cursor is None
        assert page.ticket_reference == REFS["A"]
        assert set(page.model_dump()) == {"ticket_reference", "items", "next_cursor"}
        first, second, third = page.items
        assert first.created_at == second.created_at == STAMP
        assert third.created_at < first.created_at
        assert all(item.imported for item in page.items)
        assert MARKER not in page.model_dump_json()
        if kind == "updates":
            assert set(first.model_dump()) == {"created_at", "imported", "content", "truncated_fields"}
            assert first.content == "Note 2"
            assert first.truncated_fields == ()
            assert second.content == "x"*2000 and second.truncated_fields == ("content",)
        elif kind == "status":
            assert set(first.model_dump()) == {"created_at", "imported", "from_status", "to_status"}
            assert first.from_status == "ready" and first.to_status == "done"
            assert second.from_status is None
        else:
            assert set(first.model_dump()) == {"created_at", "imported", "event_type", "field_name"}
            assert first.event_type == "ticket_created" and first.field_name == "title"
            assert second.event_type == "other" and second.field_name is None
        assert not db.new and not db.dirty and not db.deleted


def test_tied_timestamp_pagination_and_newer_append(store, kind):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        expected = listing(db, token, kind).items
        first = listing(db, token, kind, limit=1)
        assert first.items == expected[:1]
        assert first.next_cursor == f"{REFS['A']}:{kind}:2026-01-02T03:04:05.000000Z:1"
        ticket_id = db.scalar(select(Ticket.id).where(Ticket.public_id == REFS["A"]))
        add_history(db, ticket_id, STAMP + timedelta(days=1), variant=3)
        db.commit()
        second = listing(db, token, kind, limit=1, cursor=first.next_cursor)
        assert second.items == expected[1:2]
        assert second.next_cursor == f"{REFS['A']}:{kind}:2026-01-02T03:04:05.000000Z:2"
        last = listing(db, token, kind, limit=1, cursor=second.next_cursor)
        assert last.items == expected[2:] and last.next_cursor is None
        empty = listing(db, token, kind, cursor=f"{REFS['A']}:{kind}:2026-01-01T03:04:05.000000Z:1")
        assert empty.items == () and empty.next_cursor is None


@pytest.mark.parametrize("letter", list("BCDEFHK"))
def test_ineligible_parent_indistinguishable(store, kind, letter):
    engine, _, token, _, _ = store
    with Session(engine) as db, pytest.raises(tickets.MCPTicketNotFound, match="^Ticket not found[.]$"):
        listing(db, token, kind, letter)


def test_empty_archive_and_unassigned(store, kind):
    engine, _, token, _, other = store
    with Session(engine) as db:
        empty = listing(db, token, kind, "J")
        assert empty.items == () and empty.next_cursor is None
        assert len(listing(db, token, kind, "G").items) == 1
        assert len(listing(db, other, kind, "D").items) == 1
        assert len(listing(db, token, kind, "E", include_archived=True).items) == 1
        for letter in "BCDFH":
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
            db.execute(update(MCPGrant).where(MCPGrant.id == grant_id).values(
                issued_at=utc_now()-timedelta(hours=2), expires_at=utc_now()-timedelta(hours=1)))
        elif condition == "disabled":
            db.get(User, user_id).account_status = "disabled"
        elif condition == "membership":
            member = db.scalar(select(WorkspaceMembership).where(
                WorkspaceMembership.user_id == user_id, WorkspaceMembership.workspace_id == alpha))
            db.delete(member)
        else:
            binding = replace(BINDING, resource="https://wrong.example.test/mcp")
        db.commit()
    with Session(engine) as db, pytest.raises(MCPAccessDenied):
        listing(db, token, kind, binding=binding)


def test_invalid_inputs(store, kind):
    engine, _, token, _, _ = store
    prefix = f"{REFS['A']}:{kind}:"
    other_kind = "status" if kind == "updates" else "updates"
    with Session(engine) as db:
        for kwargs in (
            {"limit": 0}, {"limit": 21}, {"limit": True}, {"limit": 1.5},
            {"include_archived": 1}, {"ticket_reference": "TKT-001"},
            {"cursor": True}, {"cursor": prefix+"2026-01-02T03:04:05.000000Z:0"},
            {"cursor": prefix+"2026-01-02T03:04:05.000000Z:2147483648"},
            {"cursor": prefix+"2026-02-31T03:04:05.000000Z:1"},
            {"cursor": prefix+"2026-01-02T03:04:05Z:1"},
            {"cursor": f"{REFS['B']}:{kind}:2026-01-02T03:04:05.000000Z:1"},
            {"cursor": f"{REFS['A']}:{other_kind}:2026-01-02T03:04:05.000000Z:1"},
        ):
            with pytest.raises(tickets.MCPTicketInputError):
                listing(db, token, kind, **kwargs)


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


def test_pages_span_timestamp_groups_and_missing_boundaries(store, kind):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        ticket_id = db.scalar(select(Ticket.id).where(Ticket.public_id == REFS["A"]))
        # Unequal groups, including a group larger than the maximum page size.
        for day, count in ((2, 3), (3, 25), (4, 2)):
            for number in range(count):
                add_history(db, ticket_id, STAMP + timedelta(days=day), variant=number + 10)
        db.commit()

        # Independent reference order from the authorized ticket's source rows.
        model = {"updates": TicketUpdateEntry, "status": TicketStatusEvent,
                 "activity": TicketActivityEvent}[kind]
        expected = db.scalars(select(model).where(model.ticket_id == ticket_id)
                              .order_by(model.created_at.desc(), model.id.desc())).all()
        for size in (1, 7, 20):
            cursor = None
            seen = []
            for _ in range(len(expected) + 1):
                page = listing(db, token, kind, limit=size, cursor=cursor)
                seen.extend(page.items)
                if page.next_cursor is None:
                    break
                assert len(page.items) == size
                assert page.next_cursor != cursor
                cursor = page.next_cursor
            else:
                pytest.fail("History pagination did not terminate.")
            assert [item.created_at for item in seen] == [row.created_at for row in expected]
            if kind == "updates":
                assert [item.content for item in seen] == [row.content[:2000] for row in expected]
            # All page sizes must expose the same ordered projection.
            if size == 1:
                reference = seen
            else:
                assert seen == reference

        for stamp, ordinal in ((STAMP + timedelta(days=3), 26),
                               (STAMP + timedelta(days=1), 1),
                               (STAMP + timedelta(days=3), reads.MAX_TIE_POSITION)):
            cursor = reads._cursor(REFS["A"], kind, stamp, ordinal)
            page = listing(db, token, kind, limit=20, cursor=cursor)
            assert list(page.items) == [item for item in reference if item.created_at < stamp][:20]
