"""Credential-bound acceptance criterion and subtask reads.

The same statement selects an eligible ticket and its bounded child
projection. No separate parent lookup can authorize a stale child query.
The outer join preserves authorized empty pages without exposing hidden
parents. Never expose database IDs or unbounded child collections.
"""
from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.models.acceptance_criterion import AcceptanceCriterion
from app.models.subtask import Subtask, SubtaskStatus
from app.models.ticket import Ticket
from app.services.mcp_grants import MCPBinding
from app.services.mcp_project_reads import MAX_CONTEXT_CHARS
from app.services.mcp_ticket_reads import (
    MCPTicketInputError, MCPTicketNotFound, TICKET_REFERENCE,
    guarded_mcp_ticket_statement,
)

DEFAULT_CHILD_PAGE_SIZE = 10
MAX_CHILD_PAGE_SIZE = 20
MAX_REFERENCE_NUMBER = 2_147_483_647


class MCPChildNotFound(Exception):
    """Uniform absence for inaccessible or nonexistent child references."""


class MCPAcceptanceCriterion(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    public_reference: str
    text: str
    completed: bool
    deferred: bool
    deferred_reason: str | None
    sort_order: int
    truncated_fields: tuple[str, ...]


class MCPSubtask(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    public_reference: str
    title: str
    description: str | None
    status: SubtaskStatus
    deferred_reason: str | None
    sort_order: int
    truncated_fields: tuple[str, ...]


class MCPAcceptanceCriteriaPage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    ticket_reference: str
    acceptance_criteria: tuple[MCPAcceptanceCriterion, ...]
    next_cursor: str | None


class MCPSubtaskPage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    ticket_reference: str
    subtasks: tuple[MCPSubtask, ...]
    next_cursor: str | None


def _ticket_reference(value):
    if not isinstance(value, str) or not TICKET_REFERENCE.fullmatch(value):
        raise MCPTicketInputError("Invalid ticket reference.")
    return value


def _public_reference(ticket_reference, kind, number):
    return f"{ticket_reference}-{kind}-{number:03d}"


def _child_number(value, ticket_reference, kind):
    prefix = f"{ticket_reference}-{kind}-"
    if not isinstance(value, str) or not value.startswith(prefix):
        raise MCPTicketInputError("Invalid child reference.")
    suffix = value[len(prefix):]
    if not re.fullmatch(r"[0-9]{3,10}", suffix):
        raise MCPTicketInputError("Invalid child reference.")
    number = int(suffix)
    if not 1 <= number <= MAX_REFERENCE_NUMBER or value != _public_reference(ticket_reference, kind, number):
        raise MCPTicketInputError("Invalid child reference.")
    return number


def _bounded(column, label):
    return func.substr(column, 1, MAX_CONTEXT_CHARS + 1).label(label)


def _values(row, fields):
    values = {field: getattr(row, field) for field in fields}
    truncated = tuple(field for field, value in values.items()
                      if value is not None and len(value) > MAX_CONTEXT_CHARS)
    return ({field: value[:MAX_CONTEXT_CHARS] if value is not None else None
             for field, value in values.items()}, truncated)


_AC_COLUMNS = (
    AcceptanceCriterion.reference_number,
    _bounded(AcceptanceCriterion.text, "text"),
    AcceptanceCriterion.completed, AcceptanceCriterion.deferred,
    _bounded(AcceptanceCriterion.deferred_reason, "deferred_reason"),
    AcceptanceCriterion.sort_order,
)
_ST_COLUMNS = (
    Subtask.reference_number, func.substr(Subtask.title, 1, 200).label("title"),
    _bounded(Subtask.description, "description"), Subtask.status,
    _bounded(Subtask.deferred_reason, "deferred_reason"), Subtask.sort_order,
)


def _criterion(row, ticket_reference):
    values, truncated = _values(row, ("text", "deferred_reason"))
    return MCPAcceptanceCriterion(
        public_reference=_public_reference(ticket_reference, "AC", row.reference_number),
        completed=row.completed, deferred=row.deferred, sort_order=row.sort_order,
        truncated_fields=truncated, **values,
    )


def _subtask(row, ticket_reference):
    values, truncated = _values(row, ("description", "deferred_reason"))
    return MCPSubtask(
        public_reference=_public_reference(ticket_reference, "ST", row.reference_number),
        title=row.title, status=row.status, sort_order=row.sort_order,
        truncated_fields=truncated, **values,
    )


def _child_rows(db, *, token, binding, ticket_reference, include_archived,
                model, columns, kind, limit, cursor=None, public_reference=None):
    # The parent CTE includes live grant, workspace, ticket and parent-project
    # privacy predicates. A missing eligible parent produces zero rows.
    parent_query = guarded_mcp_ticket_statement(
        db, token=token, binding=binding, include_archived=include_archived,
        columns=(Ticket.id.label("ticket_id"),),
    )
    ticket_reference = _ticket_reference(ticket_reference)
    if type(limit) is not int or not 1 <= limit <= MAX_CHILD_PAGE_SIZE:
        raise MCPTicketInputError("Invalid page size.")
    parent = parent_query.where(Ticket.public_id == ticket_reference).cte("eligible_ticket")
    match = and_(model.ticket_id == parent.c.ticket_id,
                 model.reference_number > 0,
                 model.reference_number <= MAX_REFERENCE_NUMBER)
    if cursor is not None:
        match = and_(match, model.reference_number > _child_number(cursor, ticket_reference, kind))
    if public_reference is not None:
        match = and_(match, model.reference_number == _child_number(public_reference, ticket_reference, kind))
    query = (
        select(*columns).select_from(parent).outerjoin(model, match)
        .order_by(model.reference_number).limit(limit + 1)
    )
    rows = db.execute(query).all()
    if not rows:
        if public_reference is not None:
            raise MCPChildNotFound("Child not found.")
        raise MCPTicketNotFound("Ticket not found.")
    return [row for row in rows if row.reference_number is not None]


def list_mcp_acceptance_criteria(
    db: Session, *, token: str, binding: MCPBinding, ticket_reference: str,
    limit: int = DEFAULT_CHILD_PAGE_SIZE, cursor: str | None = None,
    include_archived: bool = False,
) -> MCPAcceptanceCriteriaPage:
    """List criteria by immutable per-ticket reference, not mutable sort order."""
    rows = _child_rows(
        db, token=token, binding=binding, ticket_reference=ticket_reference,
        include_archived=include_archived, model=AcceptanceCriterion,
        columns=_AC_COLUMNS, kind="AC", limit=limit, cursor=cursor,
    )
    items = tuple(_criterion(row, ticket_reference) for row in rows[:limit])
    return MCPAcceptanceCriteriaPage(
        ticket_reference=ticket_reference, acceptance_criteria=items,
        next_cursor=items[-1].public_reference if len(rows) > limit else None,
    )


def list_mcp_subtasks(
    db: Session, *, token: str, binding: MCPBinding, ticket_reference: str,
    limit: int = DEFAULT_CHILD_PAGE_SIZE, cursor: str | None = None,
    include_archived: bool = False,
) -> MCPSubtaskPage:
    """List subtasks by immutable per-ticket reference, with display sort order."""
    rows = _child_rows(
        db, token=token, binding=binding, ticket_reference=ticket_reference,
        include_archived=include_archived, model=Subtask,
        columns=_ST_COLUMNS, kind="ST", limit=limit, cursor=cursor,
    )
    items = tuple(_subtask(row, ticket_reference) for row in rows[:limit])
    return MCPSubtaskPage(
        ticket_reference=ticket_reference, subtasks=items,
        next_cursor=items[-1].public_reference if len(rows) > limit else None,
    )


def get_mcp_acceptance_criterion(
    db: Session, *, token: str, binding: MCPBinding, ticket_reference: str,
    public_reference: str, include_archived: bool = False,
) -> MCPAcceptanceCriterion:
    """Read one criterion using its full public reference and matching parent."""
    if public_reference is None:
        raise MCPTicketInputError("Invalid child reference.")
    rows = _child_rows(
        db, token=token, binding=binding, ticket_reference=ticket_reference,
        include_archived=include_archived, model=AcceptanceCriterion,
        columns=_AC_COLUMNS, kind="AC", limit=1, public_reference=public_reference,
    )
    if not rows:
        raise MCPChildNotFound("Child not found.")
    return _criterion(rows[0], ticket_reference)


def get_mcp_subtask(
    db: Session, *, token: str, binding: MCPBinding, ticket_reference: str,
    public_reference: str, include_archived: bool = False,
) -> MCPSubtask:
    """Read one subtask using its full public reference and matching parent."""
    if public_reference is None:
        raise MCPTicketInputError("Invalid child reference.")
    rows = _child_rows(
        db, token=token, binding=binding, ticket_reference=ticket_reference,
        include_archived=include_archived, model=Subtask,
        columns=_ST_COLUMNS, kind="ST", limit=1, public_reference=public_reference,
    )
    if not rows:
        raise MCPChildNotFound("Child not found.")
    return _subtask(rows[0], ticket_reference)
