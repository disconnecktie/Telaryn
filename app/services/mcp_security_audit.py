"""Record allowlisted security outcomes inside authoritative transactions.

No arbitrary payload, free-form description, URL, identity claims,
credential/digest or request headers. Actor and subject IDs come from trusted service state.
Public-client events identify a registered client and credential subject,
not an independently authenticated human or confidential client.
"""
from enum import StrEnum

from sqlalchemy.orm import Session

from app.core.time import utc_now
from app.models.mcp_security_event import MCPSecurityEvent


class SecurityEvent(StrEnum):
    CONSENT_APPROVED = "consent_approved"
    CONSENT_DENIED = "consent_denied"
    CODE_ISSUED = "code_issued"
    GRANT_ISSUED = "grant_issued"
    CODE_REPLAY = "code_replay"
    GRANT_REVOKED = "grant_revoked"
    SUBJECT_INVALIDATED = "subject_invalidated"
    ACCOUNT_DISABLED = "account_disabled"
    ACCOUNT_REACTIVATED = "account_reactivated"
    WORKSPACE_ROLE_CHANGED = "workspace_role_changed"
    WORKSPACE_MEMBERSHIP_REMOVED = "workspace_membership_removed"
    CREDENTIAL_CLEANUP = "credential_cleanup"
    READ_TOOL = "read_tool"


class ReadToolName(StrEnum):
    LIST_PROJECTS = "telaryn_list_projects"
    GET_PROJECT = "telaryn_get_project"
    LIST_TICKETS = "telaryn_list_tickets"
    GET_TICKET = "telaryn_get_ticket"
    LIST_ACCEPTANCE_CRITERIA = "telaryn_list_acceptance_criteria"
    GET_ACCEPTANCE_CRITERION = "telaryn_get_acceptance_criterion"
    LIST_SUBTASKS = "telaryn_list_subtasks"
    GET_SUBTASK = "telaryn_get_subtask"
    LIST_TICKET_UPDATES = "telaryn_list_ticket_updates"
    LIST_TICKET_STATUS_HISTORY = "telaryn_list_ticket_status_history"
    LIST_TICKET_ACTIVITY_HISTORY = "telaryn_list_ticket_activity_history"


class ReadToolOutcome(StrEnum):
    SUCCESS = "success"
    INVALID_ARGUMENTS = "invalid_arguments"
    ACCESS_DENIED = "access_denied"
    NOT_FOUND = "not_found"
    UNEXPECTED_FAILURE = "unexpected_failure"
    TIMEOUT = "timeout"


class ActorKind(StrEnum):
    BROWSER_USER = "browser_user"
    PUBLIC_CLIENT = "public_client"
    ADMINISTRATOR = "administrator"
    MAINTENANCE = "maintenance"
    INTERNAL = "internal"


def record_mcp_security_event(
    db: Session, *, event: SecurityEvent, actor_kind: ActorKind,
    subject_user_id: int, actor_user_id: int | None = None,
    workspace_id: int | None = None, client_id: str | None = None,
    consent_id: int | None = None, code_id: int | None = None,
    grant_id: int | None = None, affected_count: int = 1,
    tool_name: ReadToolName | None = None, tool_outcome: ReadToolOutcome | None = None,
) -> None:
    """Append and flush; caller owns commit/rollback. Never accept request data."""
    if not isinstance(event, SecurityEvent) or not isinstance(actor_kind, ActorKind):
        raise ValueError("Invalid MCP audit classification.")
    ids = (subject_user_id, actor_user_id, workspace_id, consent_id, code_id, grant_id)
    if (subject_user_id is None
            or any(v is not None and (type(v) is not int or v <= 0) for v in ids)
            or type(affected_count) is not int or affected_count < 0):
        raise ValueError("Invalid MCP audit identifiers.")
    if ((actor_kind in {ActorKind.BROWSER_USER, ActorKind.ADMINISTRATOR})
            != (actor_user_id is not None)):
        raise ValueError("Invalid MCP audit actor.")
    if actor_kind == ActorKind.BROWSER_USER and actor_user_id != subject_user_id:
        raise ValueError("Invalid MCP browser actor.")
    if client_id is not None and (not isinstance(client_id, str) or not 1 <= len(client_id) <= 200
            or not client_id.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in client_id)):
        raise ValueError("Invalid MCP audit client.")
    if actor_kind == ActorKind.PUBLIC_CLIENT and client_id is None:
        raise ValueError("Missing MCP audit client.")
    if event == SecurityEvent.READ_TOOL:
        if (actor_kind != ActorKind.PUBLIC_CLIENT or workspace_id is None or grant_id is None
                or consent_id is not None or code_id is not None or affected_count != 1
                or not isinstance(tool_name, ReadToolName)
                or not isinstance(tool_outcome, ReadToolOutcome)):
            raise ValueError("Invalid read tool audit classification.")
    elif tool_name is not None or tool_outcome is not None:
        raise ValueError("Unexpected tool audit classification.")
    db.add(MCPSecurityEvent(
        event=event.value, actor_kind=actor_kind.value, actor_user_id=actor_user_id,
        subject_user_id=subject_user_id, workspace_id=workspace_id, client_id=client_id,
        consent_id=consent_id, code_id=code_id, grant_id=grant_id,
        tool_name=tool_name.value if tool_name is not None else None,
        tool_outcome=tool_outcome.value if tool_outcome is not None else None,
        affected_count=affected_count, created_at=utc_now(),
    ))
    db.flush()
