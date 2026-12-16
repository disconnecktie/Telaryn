"""Internal credential-bound ticket reads for a future MCP adapter.

Never accept caller-selected identities, scopes, or database IDs. Project
privacy is inherited for assigned tickets; inconsistent or missing parent
records fail closed. Unassigned work requires the ticket's own AI opt-in
flag. No HTTP routes, child collections, writes or external calls.
"""
from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from app.models.identifiers import PUBLIC_ID_ALPHABET
from app.models.project import Project
from app.models.ticket import Ticket, TicketPriority, TicketStatus, TicketType
from app.services.mcp_authorization import TICKET_READ
from app.services.mcp_grants import MCPBinding, live_mcp_read_predicate, verify_mcp_grant
from app.services.mcp_project_reads import (
    DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, MAX_CONTEXT_CHARS, PROJECT_REFERENCE,
)
from app.services.workspaces import workspace_ticket_statement

TICKET_REFERENCE = re.compile(
    rf"TKT-[{PUBLIC_ID_ALPHABET}]{{4}}(?:-[{PUBLIC_ID_ALPHABET}]{{4}}){{2}}"
)


class MCPTicketInputError(ValueError):
    """Generic malformed input; never include submitted values."""


class MCPTicketNotFound(Exception):
    """Uniform absence for inaccessible and nonexistent tickets."""


class MCPTicketSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    public_reference: str
    display_reference: str
    title: str
    status: TicketStatus
    priority: TicketPriority
    ticket_type: TicketType
    project_reference: str | None
    project_archived: bool


class MCPTicketDetail(MCPTicketSummary):
    description: str | None
    truncated_fields: tuple[str, ...]


class MCPTicketPage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    tickets: tuple[MCPTicketSummary, ...]
    next_cursor: str | None


def _reference(value, pattern):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise MCPTicketInputError("Invalid reference.")
    return value


def guarded_mcp_ticket_statement(db, *, token, binding, include_archived, columns):
    """Shared internal ticket selection boundary for scalar and child reads."""
    principal = verify_mcp_grant(db, token=token, binding=binding, required_scope=TICKET_READ)
    if type(include_archived) is not bool:
        raise MCPTicketInputError("Invalid archive filter.")
    permitted = live_mcp_read_predicate(token=token, binding=binding, principal=principal)
    eligible_parent = and_(
        Project.workspace_id == principal.workspace_id,
        Project.ai_context_enabled.is_(True),
    )
    if not include_archived:
        eligible_parent = and_(eligible_parent, Project.archived_at.is_(None))
    return (
        workspace_ticket_statement(principal.workspace_id, *columns)
        .outerjoin(Project, Ticket.project_id == Project.id)
        .where(Ticket.ai_context_enabled.is_(True), permitted,
               or_(Ticket.project_id.is_(None), eligible_parent))
    )


_SUMMARY_COLUMNS = (
    Ticket.public_id, Ticket.workspace_ticket_number, func.substr(Ticket.title, 1, 200).label("title"),
    Ticket.status, Ticket.priority, Ticket.ticket_type,
    Project.public_id.label("project_reference"), Project.archived_at,
)


def _summary(row):
    return MCPTicketSummary(
        public_reference=row.public_id,
        display_reference=f"TKT-{row.workspace_ticket_number:03d}",
        title=row.title, status=row.status,
        priority=row.priority, ticket_type=row.ticket_type,
        project_reference=row.project_reference, project_archived=row.archived_at is not None,
    )


def list_mcp_tickets(
    db: Session, *, token: str, binding: MCPBinding, limit: int = DEFAULT_PAGE_SIZE,
    cursor: str | None = None, project_reference: str | None = None,
    status: str | None = None, include_archived: bool = False,
) -> MCPTicketPage:
    """List only eligible tickets, including unassigned work, with bounded filters.

    Parent reference is relationship metadata, not a project detail read.
    An inaccessible project filter yields an empty page, not an existence
    oracle. Cursor is a sort boundary, not a credential or record lookup.
    """
    query = guarded_mcp_ticket_statement(db, token=token, binding=binding,
                             include_archived=include_archived, columns=_SUMMARY_COLUMNS)
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
        raise MCPTicketInputError("Invalid page size.")
    if cursor is not None:
        query = query.where(Ticket.public_id > _reference(cursor, TICKET_REFERENCE))
    if project_reference is not None:
        query = query.where(Project.public_id == _reference(project_reference, PROJECT_REFERENCE))
    if status is not None:
        if type(status) is not str or status not in {value.value for value in TicketStatus}:
            raise MCPTicketInputError("Invalid status filter.")
        query = query.where(Ticket.status == TicketStatus(status))
    rows = db.execute(query.order_by(Ticket.public_id).limit(limit + 1)).all()
    tickets = tuple(_summary(row) for row in rows[:limit])
    return MCPTicketPage(tickets=tickets,
                         next_cursor=tickets[-1].public_reference if len(rows) > limit else None)


def get_mcp_ticket(
    db: Session, *, token: str, binding: MCPBinding, public_reference: str,
    include_archived: bool = False,
) -> MCPTicketDetail:
    """Return bounded scalar detail; never hydrate a ticket or its children."""
    columns = _SUMMARY_COLUMNS + (
        func.substr(Ticket.description, 1, MAX_CONTEXT_CHARS + 1).label("description"),
    )
    query = guarded_mcp_ticket_statement(db, token=token, binding=binding,
                             include_archived=include_archived, columns=columns)
    row = db.execute(query.where(
        Ticket.public_id == _reference(public_reference, TICKET_REFERENCE),
    )).one_or_none()
    if row is None:
        raise MCPTicketNotFound("Ticket not found.")
    description = row.description
    truncated = description is not None and len(description) > MAX_CONTEXT_CHARS
    return MCPTicketDetail(
        **_summary(row).model_dump(),
        description=description[:MAX_CONTEXT_CHARS] if description is not None else None,
        truncated_fields=("description",) if truncated else (),
    )
