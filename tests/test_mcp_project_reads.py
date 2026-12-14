"""Credential-bound project read services against disposable application data."""
from dataclasses import replace
from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.core.time import utc_now
from app.db.base import Base
from app.models.mcp_grant import MCPGrant
from app.models.project import Project
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.mcp_authorization import MCPAccessDenied, PROJECT_READ, TICKET_READ
from app.services.mcp_grants import MCPBinding, issue_mcp_grant, revoke_mcp_grant
from app.services import mcp_project_reads as reads
from app.services.workspaces import workspace_project_statement

BINDING = MCPBinding("https://auth.example.test/", "project-read-test", "https://mcp.example.test/mcp")
REFS = {letter: f"PRJ-{letter*4}-{letter*4}-{letter*4}" for letter in "ABCDEFG"}
VISIBLE = [REFS[k] for k in "ACE"]


@pytest.fixture
def store(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "projects.db"))
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as db:
            user = User(email="project-reader@example.com", display_name="Reader")
            db.add(user)
            db.flush()
            alpha = Workspace(name="Alpha", created_by_user_id=user.id)
            bravo = Workspace(name="Bravo", created_by_user_id=user.id)
            db.add_all([alpha, bravo])
            db.flush()
            db.add_all([WorkspaceMembership(user_id=user.id, workspace_id=w.id, role="owner")
                        for w in (alpha, bravo)])
            db.flush()
            for letter, workspace, number, enabled, archived in (
                ("A", alpha, 1, True, False),
                ("B", alpha, 2, False, False),
                ("C", alpha, 3, True, False),
                ("D", bravo, 1, True, False),
                ("E", alpha, 4, True, False),
                ("F", alpha, 5, True, True),
            ):
                db.add(Project(workspace_id=workspace.id, workspace_project_number=number,
                               public_id=REFS[letter], name=f"Project {letter}",
                               ai_context_enabled=enabled, target_date=date(2027, 1, 15),
                               description="x"*2501 if letter == "A" else f"Description {letter}",
                               purpose="Purpose", why_it_matters=None,
                               archived_at=utc_now() if archived else None,
                               archive_reason_note="Never disclose archive note" if archived else None))
            db.flush()
            grant, token = issue_mcp_grant(db, user_id=user.id, workspace_id=alpha.id,
                scopes=frozenset({PROJECT_READ}), binding=BINDING)
            _, other = issue_mcp_grant(db, user_id=user.id, workspace_id=bravo.id,
                scopes=frozenset({PROJECT_READ}), binding=BINDING)
            _, tickets = issue_mcp_grant(db, user_id=user.id, workspace_id=alpha.id,
                scopes=frozenset({TICKET_READ}), binding=BINDING)
            ids = user.id, alpha.id, grant.id
            db.commit()
        yield engine, ids, token, other, tickets
    finally:
        engine.dispose()


def list_projects(db, token, **kwargs):
    return reads.list_mcp_projects(db, **(dict(token=token, binding=BINDING) | kwargs))


def get_project(db, token, reference, **kwargs):
    return reads.get_mcp_project(db, **(dict(token=token, binding=BINDING,
                                           public_reference=reference) | kwargs))


def refs(page):
    return [item.public_reference for item in page.projects]


def test_workspace_and_privacy_filtered_at_query_boundary(store):
    engine, (_, alpha, _), token, other, _ = store
    with Session(engine) as db:
        page = list_projects(db, token)
        assert refs(page) == VISIBLE
        assert page.next_cursor is None
        assert refs(list_projects(db, other)) == [REFS["D"]]
        assert set(page.model_dump()) == {"projects", "next_cursor"}
        assert all(set(item.model_dump()) == {"public_reference", "name", "target_date", "archived"}
                   for item in page.projects)
        # Ordinary authorized UI queries must still see private and archived rows.
        assert len(db.scalars(workspace_project_statement(alpha)).all()) == 5
        assert not db.new and not db.dirty and not db.deleted


def test_cursor_pages_only_visible_rows(store):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        first = list_projects(db, token, limit=1)
        assert refs(first) == [REFS["A"]]
        assert first.next_cursor == REFS["A"]
        second = list_projects(db, token, limit=1, cursor=first.next_cursor)
        assert refs(second) == [REFS["C"]]
        assert second.next_cursor == REFS["C"]
        third = list_projects(db, token, limit=1, cursor=second.next_cursor)
        assert refs(third) == [REFS["E"]]
        assert third.next_cursor is None
        assert refs(list_projects(db, token, cursor=REFS["E"])) == []
        # A cursor is a lexical boundary, not a lookup or existence oracle.
        assert refs(list_projects(db, token, cursor=REFS["B"])) == [REFS["C"], REFS["E"]]


def test_archived_opt_in_never_overrides_privacy(store):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        assert refs(list_projects(db, token, include_archived=True)) == VISIBLE + [REFS["F"]]
        archived = get_project(db, token, REFS["F"], include_archived=True)
        assert archived.archived
        assert "archive note" not in archived.model_dump_json()
        with pytest.raises(reads.MCPProjectNotFound):
            get_project(db, token, REFS["B"], include_archived=True)


def test_detail_projection_and_text_bounds(store):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        detail = get_project(db, token, REFS["A"])
        assert detail.public_reference == REFS["A"]
        assert detail.name == "Project A" and detail.target_date == date(2027, 1, 15)
        assert detail.description == "x"*2000
        assert detail.purpose == "Purpose" and detail.why_it_matters is None
        assert detail.truncated_fields == ("description",)
        assert set(detail.model_dump()) == {
            "public_reference", "name", "target_date", "archived",
            "description", "purpose", "why_it_matters", "truncated_fields",
        }


@pytest.mark.parametrize("letter", ["B", "D", "F", "G"])
def test_absent_foreign_private_and_archived_details_indistinguishable(store, letter):
    engine, _, token, _, _ = store
    with Session(engine) as db, pytest.raises(reads.MCPProjectNotFound, match="^Project not found[.]$"):
        get_project(db, token, REFS[letter])


@pytest.mark.parametrize("condition", ["scope", "revoked", "expired", "disabled", "role",
                                       "membership", "binding", "token"])
def test_current_authorization_required_for_every_call(store, condition):
    engine, (user_id, alpha, grant_id), token, _, tickets = store
    binding = BINDING
    with Session(engine) as db:
        assert refs(list_projects(db, token)) == VISIBLE
        if condition == "scope":
            token = tickets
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
            list_projects(db, token, binding=binding)
        with pytest.raises(MCPAccessDenied):
            get_project(db, token, REFS["A"], binding=binding)


@pytest.mark.parametrize("kwargs", [
    {"limit": 0}, {"limit": 51}, {"limit": True}, {"limit": 1.5},
    {"cursor": "PRJ-001"}, {"cursor": True}, {"include_archived": 1},
])
def test_invalid_page_input_is_rejected(store, kwargs):
    engine, _, token, _, _ = store
    with Session(engine) as db, pytest.raises(reads.MCPProjectInputError):
        list_projects(db, token, **kwargs)


def test_detail_rejects_local_or_database_reference(store):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        for reference in ("PRJ-001", 1, "PRJ-AAAA-AAAA-AAA!", None):
            with pytest.raises(reads.MCPProjectInputError):
                get_project(db, token, reference)


def test_privacy_changes_are_visible_on_next_invocation(store):
    engine, _, token, _, _ = store
    with Session(engine) as db:
        assert refs(list_projects(db, token)) == VISIBLE
        db.execute(update(Project).where(Project.public_id == REFS["A"]).values(ai_context_enabled=False))
        db.commit()
        assert refs(list_projects(db, token)) == [REFS["C"], REFS["E"]]
        with pytest.raises(reads.MCPProjectNotFound):
            get_project(db, token, REFS["A"])


def test_data_query_rechecks_grant_after_initial_verification(store, monkeypatch):
    engine, (_, _, grant_id), token, _, _ = store
    original = reads.verify_mcp_grant

    def revoke_after_verification(db, **kwargs):
        principal = original(db, **kwargs)
        # Simulate the credential changing before the actual data statement.
        db.execute(update(MCPGrant).where(MCPGrant.id == grant_id).values(revoked_at=utc_now()))
        return principal

    monkeypatch.setattr(reads, "verify_mcp_grant", revoke_after_verification)
    with Session(engine) as db:
        assert refs(list_projects(db, token)) == []
        db.rollback()
        with pytest.raises(reads.MCPProjectNotFound):
            get_project(db, token, REFS["A"])
        db.rollback()
