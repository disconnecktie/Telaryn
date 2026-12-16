"""Exercise one disposable authenticated Telaryn workflow against PostgreSQL.

This module is intentionally invoked only by the container CI job after a fresh
database migration. It creates an isolated temporary user and workspace, then
uses the public API to prove local authentication, workspace ownership, UTC
timestamps, and one atomic drawer commit work with PostgreSQL.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import secrets
import json
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import select, text, func

from app.core.config import settings
from app.db.session import SessionLocal, engine
from app.main import app
from app.models.user import User
from app.models.project import Project
from app.models.ticket import Ticket
from app.models.subtask import Subtask, SubtaskStatus
from app.models.acceptance_criterion import AcceptanceCriterion
from app.models.ticket_activity_event import TicketActivityEvent
from app.models.ticket_status_event import TicketStatusEvent
from app.models.ticket_update_entry import TicketUpdateEntry
from app.models.project_lifecycle_event import ProjectLifecycleEvent
from app.models.project_ai_policy_event import ProjectAIPolicyEvent
from app.models.identifiers import generate_public_id
from app.schemas.project_import import parse_project_export
from app.services import project_import
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.auth import hash_password


def require(condition: bool, message: str) -> None:
    """Raise a focused failure so the CI log identifies the broken contract."""
    if not condition:
        raise RuntimeError(message)


def create_verification_identity(password: str) -> str:
    """Create an isolated user without changing the configured local owner."""
    token = secrets.token_hex(8)
    email = f"postgres-verification-{token}@example.com"
    with SessionLocal() as db:
        user = User(
            email=email,
            display_name="PostgreSQL verification",
            password_hash=hash_password(password),
        )
        db.add(user)
        db.flush()

        workspace = Workspace(
            name=f"PostgreSQL verification {token}",
            created_by_user_id=user.id,
        )
        db.add(workspace)
        db.flush()
        db.add(
            WorkspaceMembership(
                workspace_id=workspace.id,
                user_id=user.id,
                role="owner",
            )
        )
        db.commit()
        require(
            db.scalar(select(User).where(User.email == email)) is not None,
            "PostgreSQL verification user was not persisted.",
        )
    return email


def create_foreign_project() -> int:
    """Create a second workspace target used only to prove isolation."""
    token = secrets.token_hex(8)
    with SessionLocal() as db:
        user = User(
            email=f"postgres-isolation-{token}@example.com",
            display_name="PostgreSQL isolation verification",
            password_hash=hash_password(secrets.token_urlsafe(24)),
        )
        db.add(user)
        db.flush()
        workspace = Workspace(
            name=f"PostgreSQL isolation {token}",
            created_by_user_id=user.id,
        )
        db.add(workspace)
        db.flush()
        db.add(
            WorkspaceMembership(
                workspace_id=workspace.id,
                user_id=user.id,
                role="owner",
            )
        )
        project = Project(workspace_id=workspace.id, name="Foreign verification")
        db.add(project)
        db.commit()
        return project.id


def require_utc(value: str, label: str) -> None:
    """Confirm API timestamps remain explicit UTC instants."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(parsed.tzinfo is not None, f"{label} is missing timezone information.")
    require(
        parsed.utcoffset() == timedelta(0),
        f"{label} is not UTC.",
    )


def verify_mcp_grant_persistence(email: str) -> None:
    """Verify a grant in the disposable migrated PostgreSQL database."""
    from app.models.mcp_grant import MCPGrant
    from app.services.mcp_authorization import MCPAccessDenied, READ_SCOPES, TICKET_READ
    from app.services.mcp_grants import (
        MCPBinding, issue_mcp_grant, verify_mcp_grant, revoke_mcp_grant,
    )

    binding = MCPBinding(
        "https://auth.example.test/", "postgres-verification",
        "https://mcp.example.test/mcp",
    )
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        workspace = db.scalar(select(Workspace).where(Workspace.created_by_user_id == user.id))
        grant, token = issue_mcp_grant(
            db, user_id=user.id, workspace_id=workspace.id,
            scopes=READ_SCOPES, binding=binding,
        )
        grant_id, workspace_id = grant.id, workspace.id
        # Issuance must hold the same user lock used by lifecycle changes
        # until commit. A separate PostgreSQL transaction cannot acquire it.
        from sqlalchemy.exc import OperationalError
        with SessionLocal() as contender:
            try:
                contender.execute(select(User.id).where(
                    User.id == user.id,
                ).with_for_update(nowait=True))
            except OperationalError as error:
                require(getattr(error.orig, "sqlstate", None) == "55P03",
                        "Unexpected MCP subject-lock probe failure.")
                contender.rollback()
            else:
                raise RuntimeError("MCP issuance did not retain the user lock.")
        db.commit()
    with SessionLocal() as db:
        persisted = db.get(MCPGrant, grant_id)
        require(persisted.token_hash != token, "MCP raw credential was stored.")
        principal = verify_mcp_grant(
            db, token=token, binding=binding, required_scope=TICKET_READ,
        )
        require(principal.workspace_id == workspace_id, "MCP grant workspace mismatch.")
        revoke_mcp_grant(db, token=token, binding=binding)
        db.commit()
    with SessionLocal() as db:
        try:
            verify_mcp_grant(db, token=token, binding=binding, required_scope=TICKET_READ)
        except MCPAccessDenied:
            pass
        else:
            raise RuntimeError("Revoked MCP credential remained valid.")


def verify_mcp_code_exchange(email: str) -> None:
    """Verify migrated PostgreSQL authorization codes and single-use exchange."""
    from base64 import urlsafe_b64encode
    from datetime import timedelta
    from hashlib import sha256
    from app.core.time import utc_now
    from app.models.mcp_authorization_code import MCPAuthorizationCode as Code
    from app.models.mcp_code_grant import MCPCodeGrant
    from app.models.mcp_grant import MCPGrant
    from app.services.mcp_retention import cleanup_mcp_credentials, MCPCleanupResult, RETENTION_GRACE
    from app.services.auth import AuthContext, create_auth_session
    from app.services.mcp_authorization import MCPAccessDenied, READ_SCOPES, TICKET_READ
    from app.services.mcp_codes import MCPCodeRegistration, MCPCodeReplay, exchange_mcp_code
    from app.services.mcp_consent import begin_mcp_consent, read_mcp_consent, decide_mcp_consent
    from app.services.mcp_grants import MCPBinding, verify_mcp_grant

    binding = MCPBinding("https://auth.example.test/", "postgres-code-test",
                         "https://mcp.example.test/mcp")
    registration = MCPCodeRegistration(binding, "https://client.example.test/callback")
    verifier = secrets.token_urlsafe(48)
    challenge = urlsafe_b64encode(sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    request = dict(registration=registration, client_id=binding.client_id,
                   resource=binding.resource, redirect_uri=registration.redirect_uri)
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        workspace = db.scalar(select(Workspace).where(Workspace.created_by_user_id == user.id))
        browser, _ = create_auth_session(db, user, workspace_id=workspace.id)
        workspace_id = workspace.id
        started = begin_mcp_consent(
            db, auth=AuthContext(user=user, workspace=workspace, session=browser),
            scopes=READ_SCOPES, state="postgres-consent-state", code_challenge=challenge,
            code_challenge_method="S256", **request,
        )
        user_id, session_id = user.id, browser.id
        db.commit()
    with SessionLocal() as db:
        from app.models.auth_session import AuthSession
        auth = AuthContext(user=db.get(User, user_id), workspace=db.get(Workspace, workspace_id),
                           session=db.get(AuthSession, session_id))
        view = read_mcp_consent(db, auth=auth, registration=registration, handle=started.handle)
        require(workspace_id in {item.id for item in view.workspaces},
                "MCP consent did not display the authorized workspace.")
        result = decide_mcp_consent(
            db, auth=auth, registration=registration, handle=started.handle,
            csrf=started.csrf, decision="approve", workspace_id=workspace_id,
        )
        require(result.state == "postgres-consent-state" and result.code is not None,
                "MCP consent did not return the bound authorization result.")
        code = result.code
        db.commit()
    with SessionLocal() as db:
        grant, token = exchange_mcp_code(db, code=code, code_verifier=verifier, **request)
        grant_id = grant.id
        row = db.scalar(select(Code).where(Code.code_hash == sha256(code.encode("ascii")).hexdigest()))
        code_id = row.id
        # Exercise the retention boundary without sleeping or modifying real data.
        old = utc_now() - RETENTION_GRACE - timedelta(minutes=1)
        row.issued_at = old - timedelta(minutes=2)
        row.expires_at = old
        row.consumed_at = old - timedelta(minutes=1)
        db.commit()
    with SessionLocal() as db:
        require(cleanup_mcp_credentials(db, user_id=user_id) == MCPCleanupResult(),
                "Retention removed a code linked to a live grant.")
        require(db.get(MCPCodeGrant, code_id) is not None,
                "Retention removed a live grant linkage.")
        db.commit()
    with SessionLocal() as db:
        require(verify_mcp_grant(db, token=token, binding=binding,
                                 required_scope=TICKET_READ).workspace_id == workspace_id,
                "MCP authorization code exchange returned the wrong workspace.")
        try:
            exchange_mcp_code(db, code=code, code_verifier=verifier, **request)
        except MCPCodeReplay:
            db.commit()
        else:
            raise RuntimeError("MCP authorization code replay succeeded.")
    with SessionLocal() as db:
        try:
            verify_mcp_grant(db, token=token, binding=binding, required_scope=TICKET_READ)
        except MCPAccessDenied:
            pass
        else:
            raise RuntimeError("MCP replay-linked grant remained usable.")

    with SessionLocal() as db:
        grant = db.get(MCPGrant, grant_id)
        old = utc_now() - RETENTION_GRACE - timedelta(minutes=1)
        grant.issued_at = old - timedelta(minutes=15)
        grant.expires_at = old
        grant.revoked_at = old
        db.commit()
    with SessionLocal() as db:
        require(cleanup_mcp_credentials(db, user_id=user_id) == MCPCleanupResult(0, 1, 1, 1),
                "Expired linked credentials were not removed together.")
        db.commit()
    with SessionLocal() as db:
        require(db.get(Code, code_id) is None and db.get(MCPGrant, grant_id) is None
                and db.get(MCPCodeGrant, code_id) is None,
                "Retention left an expired credential or linkage.")
        require(db.get(AuthSession, session_id).revoked_at is None,
                "Retention changed the browser session.")
        from app.models.mcp_security_event import MCPSecurityEvent
        events = list(db.scalars(select(MCPSecurityEvent).where(
            MCPSecurityEvent.subject_user_id == user_id,
            MCPSecurityEvent.client_id == binding.client_id,
        ).order_by(MCPSecurityEvent.id)))
        require([event.event for event in events] == [
            "consent_approved", "code_issued", "grant_issued", "code_replay",
        ], "PostgreSQL audit history did not survive credential cleanup.")
        require(events[0].actor_user_id == user_id and events[2].actor_user_id is None,
                "PostgreSQL audit actor attribution mismatch.")
        require(events[2].grant_id == grant_id and events[3].code_id == code_id,
                "PostgreSQL audit credential references mismatch.")
        cleanup = db.scalar(select(MCPSecurityEvent).where(
            MCPSecurityEvent.subject_user_id == user_id,
            MCPSecurityEvent.event == "credential_cleanup",
        ))
        require(cleanup is not None and cleanup.affected_count == 3,
                "PostgreSQL credential cleanup audit count mismatch.")


def verify_mcp_maintenance(email: str) -> None:
    """Prove one committed due batch across independent PostgreSQL sessions."""
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from app.core.time import utc_now
    from app.models.mcp_grant import MCPGrant
    from app.models.mcp_login_handoff import MCPLoginHandoff
    from app.models.mcp_maintenance_state import MCPMaintenanceState
    from app.models.mcp_security_event import MCPSecurityEvent
    from app.services.mcp_authorization import READ_SCOPES
    from app.services.mcp_grants import MCPBinding, issue_mcp_grant
    from app.services.mcp_maintenance_worker import _run_due_batch
    from app.services.mcp_retention import RETENTION_GRACE, TOOL_AUDIT_RETENTION

    binding = MCPBinding("https://auth.example.test/", "postgres-maintenance-test",
                         "https://mcp.example.test/mcp")
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        workspace = db.scalar(select(Workspace).where(Workspace.created_by_user_id == user.id))
        grant, _ = issue_mcp_grant(db, user_id=user.id, workspace_id=workspace.id,
                                    scopes=READ_SCOPES, binding=binding)
        grant_id = grant.id
        grant.expires_at = utc_now() - RETENTION_GRACE - timedelta(minutes=1)
        grant.issued_at = grant.expires_at - timedelta(minutes=15)
        handoff = MCPLoginHandoff(handle_hash=secrets.token_hex(32),
                                  browser_hash=secrets.token_hex(32), request_json="{}",
                                  issuer=binding.issuer,
                                  issued_at=utc_now() - timedelta(minutes=6),
                                  expires_at=utc_now() - timedelta(minutes=1))
        db.add(handoff)
        db.flush()
        handoff_id = handoff.id
        old_audit = MCPSecurityEvent(event="read_tool", actor_kind="public_client",
                                     subject_user_id=user.id, affected_count=1,
                                     created_at=utc_now() - TOOL_AUDIT_RETENTION - timedelta(days=1))
        recent_audit = MCPSecurityEvent(event="read_tool", actor_kind="public_client",
                                        subject_user_id=user.id, affected_count=1, created_at=utc_now())
        db.add_all([old_audit, recent_audit])
        db.flush()
        old_audit_id, recent_audit_id = old_audit.id, recent_audit.id
        db.commit()

    def tick(_):
        with SessionLocal() as db:
            result = _run_due_batch(db, interval_seconds=60, batch_size=100, expire_audit=True)
            db.commit()
            return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(tick, range(2)))
    completed = [result for result in results if result is not None]
    require(len(completed) == 1, "Multiple PostgreSQL maintenance workers claimed the same tick.")
    require(completed[0].credentials.grants == 1 and completed[0].handoffs == 1,
            "PostgreSQL maintenance did not remove the expected expired artifacts.")
    require(completed[0].audit_events == 1, "PostgreSQL audit expiration count mismatch.")
    with SessionLocal() as db:
        require(db.get(MCPSecurityEvent, old_audit_id) is None and db.get(MCPSecurityEvent, recent_audit_id) is not None,
                "PostgreSQL audit expiration did not preserve recent records.")
        require(db.get(MCPGrant, grant_id) is None and db.get(MCPLoginHandoff, handoff_id) is None,
                "PostgreSQL maintenance deletion did not persist.")
        require(db.get(MCPMaintenanceState, 1).next_due_at > utc_now(),
                "PostgreSQL maintenance schedule did not advance.")


def verify_mcp_project_reads() -> None:
    """Prove real workspace and privacy predicates against migrated PostgreSQL."""
    from app.services.mcp_authorization import PROJECT_READ
    from app.services.mcp_grants import MCPBinding, issue_mcp_grant, revoke_mcp_grant
    from app.services.mcp_project_reads import (
        list_mcp_projects, get_mcp_project, MCPProjectNotFound,
    )
    from app.services.mcp_authorization import MCPAccessDenied

    email = create_verification_identity(secrets.token_urlsafe(24))
    binding = MCPBinding("https://auth.example.test/", "postgres-project-read-test",
                         "https://mcp.example.test/mcp")
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        alpha = db.scalar(select(Workspace).where(Workspace.created_by_user_id == user.id))
        bravo = Workspace(name="Other verification workspace", created_by_user_id=user.id)
        db.add(bravo)
        db.flush()
        db.add(WorkspaceMembership(user_id=user.id, workspace_id=bravo.id, role="owner"))
        db.flush()
        visible = Project(workspace_id=alpha.id, name="Visible verification project",
                          description="x" * 2500, ai_context_enabled=True)
        private = Project(workspace_id=alpha.id, name="Private verification project",
                          ai_context_enabled=False)
        foreign = Project(workspace_id=bravo.id, name="Foreign verification project",
                          ai_context_enabled=True)
        db.add_all([visible, private, foreign])
        db.flush()
        visible_ref, private_ref, foreign_ref = visible.public_id, private.public_id, foreign.public_id
        _, token = issue_mcp_grant(db, user_id=user.id, workspace_id=alpha.id,
                                  scopes=frozenset({PROJECT_READ}), binding=binding)
        db.commit()
    with SessionLocal() as db:
        page = list_mcp_projects(db, token=token, binding=binding, limit=1)
        require([item.public_reference for item in page.projects] == [visible_ref]
                and page.next_cursor is None, "MCP project pagination disclosed hidden work.")
        detail = get_mcp_project(db, token=token, binding=binding, public_reference=visible_ref)
        require(detail.description == "x" * 2000 and detail.truncated_fields == ("description",),
                "MCP project context was not bounded.")
        for reference in (private_ref, foreign_ref):
            try:
                get_mcp_project(db, token=token, binding=binding, public_reference=reference)
            except MCPProjectNotFound:
                pass
            else:
                raise RuntimeError("MCP project detail disclosed hidden work.")
        revoke_mcp_grant(db, token=token, binding=binding)
        db.commit()
    with SessionLocal() as db:
        try:
            list_mcp_projects(db, token=token, binding=binding)
        except MCPAccessDenied:
            pass
        else:
            raise RuntimeError("Revoked credential returned MCP project data.")


def verify_mcp_ticket_reads() -> None:
    """Verify scalar ticket reads, filters and inherited privacy on PostgreSQL."""
    from app.services.mcp_authorization import MCPAccessDenied, TICKET_READ
    from app.services.mcp_grants import MCPBinding, issue_mcp_grant, revoke_mcp_grant
    from app.services.mcp_ticket_reads import (
        list_mcp_tickets, get_mcp_ticket, MCPTicketNotFound,
    )
    from app.services.mcp_ticket_child_reads import (
        list_mcp_acceptance_criteria, list_mcp_subtasks,
        get_mcp_acceptance_criterion, get_mcp_subtask, MCPChildNotFound,
    )
    from app.services.mcp_ticket_history_reads import (
        list_mcp_ticket_updates, list_mcp_ticket_status_history, list_mcp_ticket_activity_history,
    )
    from app.models.ticket import TicketStatus
    from app.core.time import utc_now

    email = create_verification_identity(secrets.token_urlsafe(24))
    binding = MCPBinding("https://auth.example.test/", "postgres-ticket-read-test",
                         "https://mcp.example.test/mcp")
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        alpha = db.scalar(select(Workspace).where(Workspace.created_by_user_id == user.id))
        bravo = Workspace(name="Other ticket verification workspace", created_by_user_id=user.id)
        db.add(bravo)
        db.flush()
        db.add(WorkspaceMembership(user_id=user.id, workspace_id=bravo.id, role="owner"))
        db.flush()
        parent = Project(workspace_id=alpha.id, name="Visible ticket parent")
        private = Project(workspace_id=alpha.id, name="Private ticket parent", ai_context_enabled=False)
        foreign = Project(workspace_id=bravo.id, name="Foreign ticket parent")
        archived = Project(workspace_id=alpha.id, name="Archived ticket parent",
                           archived_at=utc_now())
        db.add_all([parent, private, foreign, archived])
        db.flush()
        visible = Ticket(workspace_id=alpha.id, project_id=parent.id, title="Visible ticket",
                         description="x" * 2500, status=TicketStatus.DONE)
        unassigned = Ticket(workspace_id=alpha.id, title="Unassigned ticket")
        archive_ticket = Ticket(workspace_id=alpha.id, project_id=archived.id, title="Archived ticket")
        hidden = [
            Ticket(workspace_id=alpha.id, project_id=parent.id, title="Private ticket",
                   ai_context_enabled=False),
            Ticket(workspace_id=alpha.id, project_id=private.id, title="Private parent ticket"),
            Ticket(workspace_id=bravo.id, project_id=foreign.id, title="Foreign ticket"),
            Ticket(workspace_id=alpha.id, project_id=foreign.id, title="Inconsistent parent"),
        ]
        db.add_all([visible, unassigned, archive_ticket, *hidden])
        db.flush()
        visible_ref, unassigned_ref, archived_ref, parent_ref = (
            visible.public_id, unassigned.public_id, archive_ticket.public_id, parent.public_id,
        )
        hidden_refs = [ticket.public_id for ticket in hidden]
        for ticket in (visible, archive_ticket, *hidden):
            db.add_all([
                AcceptanceCriterion(ticket_id=ticket.id, reference_number=1, text="x" * 2500,
                                    deferred=True, deferred_reason="r" * 2500),
                Subtask(ticket_id=ticket.id, reference_number=1, title="Verification subtask",
                        description="x" * 2500, status=SubtaskStatus.DEFERRED,
                        deferred_reason="r" * 2500),
            ])
        db.add_all([
            AcceptanceCriterion(ticket_id=visible.id, reference_number=1000, text="Later criterion"),
            Subtask(ticket_id=visible.id, reference_number=1000, title="Later subtask"),
        ])
        db.flush()
        history_stamp = utc_now()
        marker = "PRIVATE-HISTORY-MARKER"
        for ticket in (visible, archive_ticket, *hidden):
            db.add_all([
                TicketUpdateEntry(ticket_id=ticket.id, content="x" * 2500,
                                  created_at=history_stamp, imported=True, imported_author=marker),
                TicketStatusEvent(ticket_id=ticket.id, from_status="ready", to_status="done",
                                  created_at=history_stamp, imported=True, imported_author=marker, note=marker),
                TicketActivityEvent(ticket_id=ticket.id, event_type="ticket_created", field_name="title",
                                    created_at=history_stamp, imported=True, actor_id=marker,
                                    new_value={"private": marker}, note=marker),
            ])
        db.flush()
        db.add_all([
            TicketUpdateEntry(ticket_id=visible.id, content="Later tied note", created_at=history_stamp),
            TicketStatusEvent(ticket_id=visible.id, from_status=marker, to_status="done",
                              created_at=history_stamp, note=marker, imported=True),
            TicketActivityEvent(ticket_id=visible.id, event_type=marker, field_name=marker,
                                created_at=history_stamp, previous_value={"private": marker}, imported=True),
        ])
        db.flush()
        _, token = issue_mcp_grant(db, user_id=user.id, workspace_id=alpha.id,
                                  scopes=frozenset({TICKET_READ}), binding=binding)
        db.commit()
    with SessionLocal() as db:
        page = list_mcp_tickets(db, token=token, binding=binding, limit=1)
        require(len(page.tickets) == 1 and page.next_cursor is not None,
                "MCP ticket first page was not bounded.")
        next_page = list_mcp_tickets(db, token=token, binding=binding,
                                     cursor=page.next_cursor, limit=1)
        require({item.public_reference for item in (*page.tickets, *next_page.tickets)}
                == {visible_ref, unassigned_ref} and next_page.next_cursor is None,
                "MCP ticket pagination disclosed hidden work.")
        filtered = list_mcp_tickets(db, token=token, binding=binding,
                                    project_reference=parent_ref, status="done")
        require([item.public_reference for item in filtered.tickets] == [visible_ref],
                "MCP ticket filters did not preserve privacy.")
        detail = get_mcp_ticket(db, token=token, binding=binding, public_reference=visible_ref)
        require(detail.description == "x" * 2000 and detail.truncated_fields == ("description",),
                "MCP ticket context was not bounded.")
        require(get_mcp_ticket(db, token=token, binding=binding, public_reference=archived_ref,
                               include_archived=True).project_archived,
                "MCP ticket archive opt-in failed.")
        for reference in (*hidden_refs, archived_ref):
            try:
                get_mcp_ticket(db, token=token, binding=binding, public_reference=reference)
            except MCPTicketNotFound:
                pass
            else:
                raise RuntimeError("MCP ticket detail disclosed hidden work.")
        for kind, listing, getter, item_field, text_field in (
            ("AC", list_mcp_acceptance_criteria, get_mcp_acceptance_criterion, "acceptance_criteria", "text"),
            ("ST", list_mcp_subtasks, get_mcp_subtask, "subtasks", "description"),
        ):
            args = dict(token=token, binding=binding, ticket_reference=visible_ref)
            child_page = listing(db, **args, limit=1)
            first_ref = f"{visible_ref}-{kind}-001"
            last_ref = f"{visible_ref}-{kind}-1000"
            require(child_page.next_cursor == first_ref, "MCP child first cursor mismatch.")
            require([item.public_reference for item in getattr(child_page, item_field)] == [first_ref],
                    "MCP child first page mismatch.")
            last_page = listing(db, **args, cursor=first_ref, limit=1)
            require([item.public_reference for item in getattr(last_page, item_field)] == [last_ref]
                    and last_page.next_cursor is None, "MCP child numeric pagination mismatch.")
            item = getter(db, **args, public_reference=first_ref)
            require(getattr(item, text_field) == "x" * 2000 and item.deferred_reason == "r" * 2000
                    and item.truncated_fields == (text_field, "deferred_reason"),
                    "MCP child bounds mismatch.")
            empty = listing(db, token=token, binding=binding, ticket_reference=unassigned_ref)
            require(not getattr(empty, item_field) and empty.next_cursor is None,
                    "Authorized empty ticket did not yield empty child page.")
            require(len(getattr(listing(db, token=token, binding=binding, ticket_reference=archived_ref,
                                        include_archived=True), item_field)) == 1,
                    "MCP child archive opt-in failed.")
            for reference in (*hidden_refs, archived_ref):
                try:
                    listing(db, token=token, binding=binding, ticket_reference=reference)
                except MCPTicketNotFound:
                    pass
                else:
                    raise RuntimeError("MCP child list disclosed hidden work.")
                try:
                    getter(db, token=token, binding=binding, ticket_reference=reference,
                           public_reference=f"{reference}-{kind}-001")
                except MCPChildNotFound:
                    pass
                else:
                    raise RuntimeError("MCP child detail disclosed hidden work.")
        for listing in (list_mcp_ticket_updates, list_mcp_ticket_status_history,
                        list_mcp_ticket_activity_history):
            args = dict(token=token, binding=binding, ticket_reference=visible_ref)
            first = listing(db, **args, limit=1)
            require(len(first.items) == 1 and first.next_cursor is not None,
                    "MCP history first page mismatch.")
            last = listing(db, **args, limit=1, cursor=first.next_cursor)
            require(len(last.items) == 1 and last.next_cursor is None,
                    "MCP history tied timestamp pagination failed.")
            require(first.items + last.items == listing(db, **args).items,
                    "MCP history pagination did not preserve ordering.")
            require(marker not in first.model_dump_json() and marker not in last.model_dump_json(),
                    "MCP history disclosed excluded metadata.")
            if listing is list_mcp_ticket_updates:
                require(last.items[0].content == "x" * 2000
                        and last.items[0].truncated_fields == ("content",),
                        "MCP progress content bound failed.")
            elif listing is list_mcp_ticket_status_history:
                require(first.items[0].from_status is None, "Unrecognized status was not suppressed.")
            else:
                require(first.items[0].event_type == "other" and first.items[0].field_name is None,
                        "Unrecognized event metadata was not suppressed.")
            require(not listing(db, token=token, binding=binding,
                                ticket_reference=unassigned_ref).items,
                    "Authorized empty history did not return empty page.")
            require(len(listing(db, token=token, binding=binding, ticket_reference=archived_ref,
                                include_archived=True).items) == 1, "History archive opt-in failed.")
            for reference in (*hidden_refs, archived_ref):
                try:
                    listing(db, token=token, binding=binding, ticket_reference=reference)
                except MCPTicketNotFound:
                    pass
                else:
                    raise RuntimeError("MCP history disclosed hidden work.")
        # Exercise a page boundary within a large tie group and across timestamps
        # in the migrated PostgreSQL database, not just the SQLite unit suite.
        from datetime import timedelta
        from sqlalchemy import event
        older_stamp = history_stamp - timedelta(days=1)
        newer_stamp = history_stamp + timedelta(days=1)
        ticket_id = db.scalar(select(Ticket.id).where(Ticket.public_id == unassigned_ref))
        for number in range(60):
            stamp = history_stamp if number < 55 else newer_stamp
            db.add_all([
                TicketUpdateEntry(ticket_id=ticket_id, content=f"Bounded note {number}", created_at=stamp),
                TicketStatusEvent(ticket_id=ticket_id, from_status="ready", to_status="done", created_at=stamp),
                TicketActivityEvent(ticket_id=ticket_id, event_type="ticket_created", created_at=stamp),
            ])
        db.add_all([
            TicketUpdateEntry(ticket_id=ticket_id, content="Older note", created_at=older_stamp),
            TicketStatusEvent(ticket_id=ticket_id, from_status="ready", to_status="done", created_at=older_stamp),
            TicketActivityEvent(ticket_id=ticket_id, event_type="ticket_created", created_at=older_stamp),
        ])
        db.commit()
        for listing in (list_mcp_ticket_updates, list_mcp_ticket_status_history,
                        list_mcp_ticket_activity_history):
            args = dict(token=token, binding=binding, ticket_reference=unassigned_ref)
            cursor = None
            seen = []
            for _ in range(10):
                captured = []
                connection = db.connection()

                def capture(_conn, _cursor, statement, parameters, _context, _executemany):
                    if "ranked_history" in statement and "history_page" in statement:
                        captured.append((statement, parameters))

                event.listen(connection, "before_cursor_execute", capture)
                try:
                    page = listing(db, **args, limit=7, cursor=cursor)
                finally:
                    event.remove(connection, "before_cursor_execute", capture)
                require(len(captured) == 1, "Expected one guarded history query.")
                statement, parameters = captured[0]
                plan = connection.exec_driver_sql(
                    "EXPLAIN (ANALYZE, FORMAT JSON) " + statement, parameters,
                ).scalar_one()
                if isinstance(plan, str):
                    import json
                    plan = json.loads(plan)

                def nodes(node):
                    yield node
                    for child in node.get("Plans", []):
                        yield from nodes(child)

                windows = [node for node in nodes(plan[0]["Plan"])
                           if node["Node Type"] == "WindowAgg"]
                require(bool(windows), "Missing history window node.")
                for window in windows:
                    require(bool(window.get("Plans")) and
                            all(child["Actual Rows"] <= 8 for child in window["Plans"]),
                            "History window consumed more than one bounded page.")
                seen.extend(page.items)
                if page.next_cursor is None:
                    break
                cursor = page.next_cursor
            else:
                raise RuntimeError("PostgreSQL history pagination did not terminate.")
            require([item.created_at for item in seen] ==
                    [newer_stamp] * 5 + [history_stamp] * 55 + [older_stamp],
                    "PostgreSQL history pagination lost or duplicated a timestamp group.")
            if listing is list_mcp_ticket_updates:
                require([item.content for item in seen] ==
                        [f"Bounded note {number}" for number in reversed(range(60))] + ["Older note"],
                        "PostgreSQL history pagination lost or duplicated a note.")
        revoke_mcp_grant(db, token=token, binding=binding)
        db.commit()
    with SessionLocal() as db:
        try:
            list_mcp_tickets(db, token=token, binding=binding)
        except MCPAccessDenied:
            pass
        else:
            raise RuntimeError("Revoked credential returned MCP ticket data.")
        for listing in (list_mcp_acceptance_criteria, list_mcp_subtasks):
            try:
                listing(db, token=token, binding=binding, ticket_reference=visible_ref)
            except MCPAccessDenied:
                pass
            else:
                raise RuntimeError("Revoked credential returned MCP child data.")
        for listing in (list_mcp_ticket_updates, list_mcp_ticket_status_history,
                        list_mcp_ticket_activity_history):
            try:
                listing(db, token=token, binding=binding, ticket_reference=visible_ref)
            except MCPAccessDenied:
                pass
            else:
                raise RuntimeError("Revoked credential returned MCP history.")




def verify_mcp_tool_audit() -> None:
    """Verify durable, metadata-only tool attribution on migrated PostgreSQL."""
    from app.models.mcp_grant import MCPGrant
    from app.models.mcp_security_event import MCPSecurityEvent
    from app.services.mcp_authorization import PROJECT_READ
    from app.services.mcp_grants import (
        MCPBinding, issue_mcp_grant, revoke_mcp_grant, verify_mcp_transport_attribution,
    )
    from app.services.mcp_security_audit import (
        ActorKind, SecurityEvent, ReadToolName, ReadToolOutcome, record_mcp_security_event,
    )
    email = create_verification_identity(secrets.token_urlsafe(24))
    binding = MCPBinding("https://auth.example.test/", "postgres-tool-audit",
                         "https://mcp.example.test/mcp")
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        workspace = db.scalar(select(Workspace).where(Workspace.created_by_user_id == user.id))
        grant, token = issue_mcp_grant(db, user_id=user.id, workspace_id=workspace.id,
                                     scopes=frozenset({PROJECT_READ}), binding=binding)
        expected = (user.id, workspace.id, grant.id)
        db.commit()
    with SessionLocal() as db:
        principal, grant_id = verify_mcp_transport_attribution(db, token=token, binding=binding)
        require((principal.user_id, principal.workspace_id, grant_id) == expected,
                "Transport audit attribution mismatch.")
    with SessionLocal() as db:
        revoke_mcp_grant(db, token=token, binding=binding)
        db.commit()
    with SessionLocal() as db:
        record_mcp_security_event(
            db, event=SecurityEvent.READ_TOOL, actor_kind=ActorKind.PUBLIC_CLIENT,
            subject_user_id=principal.user_id, workspace_id=principal.workspace_id,
            grant_id=grant_id, client_id=binding.client_id,
            tool_name=ReadToolName.LIST_PROJECTS, tool_outcome=ReadToolOutcome.ACCESS_DENIED,
        )
        db.commit()
    with SessionLocal() as db:
        row = db.scalar(select(MCPSecurityEvent).where(
            MCPSecurityEvent.grant_id == grant_id, MCPSecurityEvent.event == "read_tool"))
        require(row is not None and (row.subject_user_id, row.workspace_id, row.grant_id) == expected,
                "Durable tool attribution mismatch.")
        require(row.tool_name == "telaryn_list_projects" and row.tool_outcome == "access_denied"
                and row.client_id == binding.client_id and row.actor_user_id is None,
                "Durable tool classification mismatch.")
        require(db.get(MCPGrant, grant_id).revoked_at is not None,
                "Audit unexpectedly changed credential revocation.")



def verify_mcp_resource_limits() -> None:
    """Prove the isolated MCP pool enforces real PostgreSQL statement and lock bounds."""
    from sqlalchemy.exc import DBAPIError, TimeoutError as PoolTimeoutError
    from contextlib import ExitStack
    from app.services.mcp_resource_limits import (
        mcp_session_factory, PG_POOL_SIZE, PG_STATEMENT_TIMEOUT_MS,
        PG_LOCK_TIMEOUT_MS, PG_IDLE_TRANSACTION_TIMEOUT_MS,
    )

    def timeouts(db):
        return dict(db.execute(text(
            "SELECT name, setting FROM pg_settings WHERE name IN "
            "('statement_timeout', 'lock_timeout', 'idle_in_transaction_session_timeout')"
        )).all())

    with SessionLocal() as db:
        baseline = timeouts(db)
    with mcp_session_factory(SessionLocal) as factory:
        require(factory is not SessionLocal, "MCP shared the browser database pool.")
        with factory() as db:
            expected = {"statement_timeout": str(PG_STATEMENT_TIMEOUT_MS),
                        "lock_timeout": str(PG_LOCK_TIMEOUT_MS),
                        "idle_in_transaction_session_timeout": str(PG_IDLE_TRANSACTION_TIMEOUT_MS)}
            require(timeouts(db) == expected, "MCP PostgreSQL timeout configuration mismatch.")
            try:
                db.execute(text("SELECT pg_sleep(4)"))
            except DBAPIError as error:
                require(getattr(error.orig, "sqlstate", None) == "57014",
                        "Unexpected PostgreSQL statement timeout result.")
                db.rollback()
            else:
                raise RuntimeError("MCP PostgreSQL statement timeout was not enforced.")
            require(db.scalar(text("SELECT 1")) == 1, "MCP connection did not recover after timeout.")

        with factory() as holder, factory() as contender:
            holder.execute(text("SELECT pg_advisory_xact_lock(13727)"))
            try:
                contender.execute(text("SELECT pg_advisory_xact_lock(13727)"))
            except DBAPIError as error:
                require(getattr(error.orig, "sqlstate", None) == "55P03",
                        "Unexpected PostgreSQL lock timeout result.")
                contender.rollback()
            else:
                raise RuntimeError("MCP PostgreSQL lock timeout was not enforced.")

        with ExitStack() as stack:
            for _ in range(PG_POOL_SIZE):
                stack.enter_context(factory()).execute(text("SELECT 1"))
            extra = stack.enter_context(factory())
            try:
                extra.execute(text("SELECT 1"))
            except PoolTimeoutError:
                pass
            else:
                raise RuntimeError("MCP database pool exceeded its configured capacity.")

    with SessionLocal() as db:
        require(timeouts(db) == baseline, "MCP changed browser database timeout settings.")


def main() -> None:
    """Run the authenticated PostgreSQL integration proof for container CI."""
    require(engine.dialect.name == "postgresql", "Verification must use PostgreSQL.")

    password = secrets.token_urlsafe(24)
    email = create_verification_identity(password)
    verify_mcp_grant_persistence(email)
    verify_mcp_code_exchange(email)
    verify_mcp_maintenance(email)
    verify_mcp_project_reads()
    verify_mcp_ticket_reads()
    verify_mcp_tool_audit()
    verify_mcp_resource_limits()
    foreign_project_id = create_foreign_project()
    origin = settings.frontend_origins.split(",", maxsplit=1)[0].strip()
    headers = {"Origin": origin}
    suffix = secrets.token_hex(4)

    # HTTPS keeps the proof valid when staging marks its session cookie Secure.
    with TestClient(app, base_url="https://telaryn-verification.invalid") as client:
        login = client.post(
            "/auth/login",
            headers=headers,
            json={"email": email, "password": password},
        )
        require(login.status_code == 200, f"Login failed: {login.status_code}")
        require(login.json()["email"] == email, "Login returned the wrong identity.")

        foreign_project = client.get(f"/projects/{foreign_project_id}", headers=headers)
        require(
            foreign_project.status_code == 404,
            "Authenticated recovery verification crossed the workspace boundary.",
        )

        project = client.post(
            "/projects/",
            headers=headers,
            json={"name": f"PostgreSQL verification {suffix}"},
        )
        require(project.status_code == 201, f"Project creation failed: {project.status_code}")
        project_id = project.json()["id"]
        require_utc(project.json()["created_at"], "Project created_at")

        ticket = client.post(
            "/tickets/",
            headers=headers,
            json={
                "title": "Verify PostgreSQL drawer commit",
                "description": "Created only by the disposable integration proof.",
                "project_id": project_id,
                "acceptance_criteria": [{"text": "Commit through the drawer"}],
                "subtasks": [{"title": "Verify activity evidence"}],
            },
        )
        require(ticket.status_code == 201, f"Ticket creation failed: {ticket.status_code}")
        ticket_data = ticket.json()
        require_utc(ticket_data["created_at"], "Ticket created_at")

        committed = client.put(
            f"/tickets/{ticket_data['id']}/drawer-session",
            headers=headers,
            json={
                "ticket": {
                    "title": "Verify PostgreSQL drawer commit",
                    "description": "Committed as one reviewed PostgreSQL transaction.",
                    "priority": "medium",
                    "ticket_type": "task",
                    "status": "ready",
                    "project_id": project_id,
                },
                "acceptance_criteria": [
                    {"text": "Commit through the drawer", "completed": True}
                ],
                "subtasks": [
                    {"title": "Verify activity evidence", "status": "done"}
                ],
                "note": "PostgreSQL drawer verification completed.",
            },
        )
        require(
            committed.status_code == 200,
            f"Drawer commit failed: {committed.status_code}",
        )
        result = committed.json()
        require(
            result["acceptance_criteria"][0]["completed"] is True,
            "Drawer criterion completion was not persisted.",
        )
        require(
            result["subtasks"][0]["status"] == "done",
            "Drawer subtask completion was not persisted.",
        )

        activity = client.get(
            f"/tickets/{ticket_data['id']}/activity-events",
            headers=headers,
        )
        require(activity.status_code == 200, f"Activity lookup failed: {activity.status_code}")
        drawer_events = [
            event
            for event in activity.json()
            if event["event_type"] == "drawer_session_committed"
        ]
        require(len(drawer_events) == 1, "Drawer commit did not produce one activity event.")
        require_utc(drawer_events[0]["created_at"], "Drawer activity created_at")


        verify_project_import(client, headers, project_id)


def synthetic_project():
    stamp = "2026-01-01T12:00:00Z"
    identity = dict(local_reference="PRJ-001", public_reference=generate_public_id("PRJ"),
                    name="Synthetic import verification", archived=False)
    project = dict(identity, created_at=stamp, updated_at=stamp, private=True,
                   life_context="work", purpose="Synthetic fidelity", target_date="2027-01-01")
    entries = []
    statuses = ("ready", "in_progress", "blocked", "review", "done", "cancelled")
    subtask_statuses = ("todo", "in_progress", "done", "cancelled", "deferred")
    for i in range(150):
        public = generate_public_id("TKT")
        ticket = dict(local_reference=f"TKT-{i+1:03d}", public_reference=public,
                      title=f"Synthetic ticket {i}", status=statuses[i % 6],
                      priority="high", type="development", private=i % 2 == 0,
                      created_at=stamp, updated_at=stamp)
        criteria = [dict(reference=f"AC-{j+1:03d}", public_reference=f"{public}-AC-{j+1:03d}",
                         text="Synthetic criterion", completed=j == 0, deferred=j == 1,
                         created_at=stamp, updated_at=stamp,
                         completed_at=stamp if j == 0 else None,
                         deferred_at=stamp if j == 1 else None,
                         deferred_reason="Synthetic deferral" if j == 1 else None)
                    for j in range(12)]
        subtasks = [dict(reference=f"ST-{j+1:03d}", public_reference=f"{public}-ST-{j+1:03d}",
                         title="Synthetic subtask", status=subtask_statuses[j % 5],
                         created_at=stamp, updated_at=stamp,
                         completed_at=stamp if j % 5 == 2 else None,
                         deferred_at=stamp if j % 5 == 4 else None,
                         deferred_reason="Synthetic deferral" if j % 5 == 4 else None)
                    for j in range(10)]
        entries.append(dict(schema="atlas.ticket-export", schema_version="1.0",
                            exported_at=stamp, ticket=ticket, project=identity,
                            acceptance_criteria=criteria, subtasks=subtasks,
                            updates=[dict(content="Synthetic update", author="Source actor",
                                          created_at=stamp, attachment_count=0)],
                            status_history=[{"from":"ready", "to":"done", "note":"Synthetic transition",
                                             "author":"Source actor", "created_at":stamp}],
                            activity_history=[dict(event_type="ticket_created", actor_type="user",
                                                   created_at=stamp, new_value={"title":"Synthetic", "index":j})
                                              for j in range(4)]))
    return dict(schema="atlas.project-export", schema_version="1.0", ticket_schema_version="1.0",
                exported_at=stamp, project=project, ticket_count=len(entries), tickets=entries,
                lifecycle_history=[dict(action="life_context_changed", previous_life_context="personal",
                                        new_life_context="work", author="Source actor", created_at=stamp)],
                ai_context_policy_history=[dict(previous_ai_context_enabled=True,
                                                new_ai_context_enabled=False, author="Source actor",
                                                created_at=stamp)])


def normalized_snapshot(document):
    """Compare every supported field after normalizing documented import differences."""
    snapshot = parse_project_export(json.dumps(document).encode()).model_dump(mode="json", by_alias=True)
    snapshot.pop("exported_at")
    snapshot["project"].pop("local_reference")
    for entry in snapshot["tickets"]:
        entry.pop("exported_at")
        entry["ticket"].pop("local_reference")
        entry["project"].pop("local_reference")
        for key in ("updates", "status_history", "activity_history"):
            for record in entry[key]:
                record["imported"] = True
    for key in ("lifecycle_history", "ai_context_policy_history"):
        for record in snapshot[key]:
            record["imported"] = True
    snapshot["tickets"].sort(key=lambda entry: entry["ticket"]["public_reference"])
    return snapshot


def database_counts():
    models = (Project, Ticket, AcceptanceCriterion, Subtask, TicketUpdateEntry,
              TicketStatusEvent, TicketActivityEvent, ProjectLifecycleEvent,
              ProjectAIPolicyEvent, User, Workspace, WorkspaceMembership)
    with SessionLocal() as db:
        counts = tuple(db.scalar(select(func.count()).select_from(model)) for model in models)
        counters = tuple(db.execute(select(Workspace.id, Workspace.next_project_number,
                                          Workspace.next_ticket_number).order_by(Workspace.id)).all())
        return counts, counters


def verify_project_import(client, headers, existing_project_id):
    with engine.connect() as connection:
        labels = set(connection.execute(text(
            "SELECT enumlabel FROM pg_enum JOIN pg_type ON pg_type.oid = pg_enum.enumtypid "
            "WHERE pg_type.typname = 'subtaskstatus'"
        )).scalars())
    require(labels == {status.name for status in SubtaskStatus}, "PostgreSQL subtask enum mismatch.")
    source = synthetic_project()
    raw = json.dumps(source).encode()
    upload_headers = {**headers, "Content-Type": "application/json"}
    before = database_counts()
    baseline = client.get(f"/projects/{existing_project_id}/export.json").json()
    preview = client.post("/projects/import/preview", content=raw, headers=upload_headers)
    require(preview.status_code == 200, f"Import preview failed: {preview.status_code}")
    require(preview.json()["can_import"], "Import preview unexpectedly blocked.")
    require(database_counts() == before, "Import preview changed persistent records.")
    approval = {**upload_headers, "X-Project-Import-Approval": preview.json()["approval_token"]}
    require(client.post("/projects/import/apply", content=raw, headers=upload_headers).status_code == 409,
            "Import without approval was accepted.")

    # Force a real PostgreSQL error after all history has been flushed.
    stage_history = project_import.stage_imported_history
    def fail_after_history(db, **kwargs):
        stage_history(db, **kwargs)
        db.execute(text("SELECT CAST('synthetic-invalid-integer' AS INTEGER)"))

    with patch.object(project_import, "stage_imported_history", fail_after_history):
        failed = client.post("/projects/import/apply", content=raw, headers=approval)
    require(failed.status_code == 500, "Forced PostgreSQL failure was not rejected.")
    require(database_counts() == before, "Failed import left persistent changes.")

    response = client.post("/projects/import/apply", content=raw, headers=approval)
    require(response.status_code == 201, f"PostgreSQL import failed: {response.status_code}")
    result = response.json()
    expected = dict(tickets=150, acceptance_criteria=1800, subtasks=1500, updates=150,
                    status_history=150, activity_history=600, lifecycle_history=1,
                    ai_context_policy_history=1, unavailable_attachments=0)
    require(result["counts"] == expected, "Import summary counts differ.")
    require(len(result["reference_mappings"]) == 151, "Missing reference mappings.")
    exported = client.get(f"/projects/{result['project_id']}/export.json")
    require(exported.status_code == 200, "Imported project export failed.")
    restored = exported.json()
    require(normalized_snapshot(restored) == normalized_snapshot(source),
            "PostgreSQL import/export fidelity mismatch.")
    for entry in restored["tickets"]:
        for key in ("updates", "status_history", "activity_history"):
            require(all(record.get("imported") is True for record in entry[key]),
                    "Missing ticket history provenance.")
    for key in ("lifecycle_history", "ai_context_policy_history"):
        require(all(record.get("imported") is True for record in restored[key]),
                "Missing project history provenance.")
    after = database_counts()
    require(client.post("/projects/import/apply", content=raw, headers=approval).status_code == 409,
            "Duplicate import accepted.")
    require(database_counts() == after, "Duplicate import changed records.")
    require(normalized_snapshot(client.get(f"/projects/{existing_project_id}/export.json").json())
            == normalized_snapshot(baseline), "Existing project changed.")
    print("PostgreSQL import verified: 150 tickets, full supported snapshot, rollback, replay and provenance.")


if __name__ == "__main__":
    main()
