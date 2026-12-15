"""Credential-bound progress updates and sanitized ticket history.

Do not reuse the browser's unbounded unified timeline: historical JSON
snapshots can contain internal identifiers, private former relationships,
and imported arbitrary fields. Project only explicit safe metadata and
bounded current-ticket progress notes. No actor or attachment information.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.models.ticket import Ticket, TicketStatus
from app.models.ticket_activity_event import TicketActivityEvent
from app.models.ticket_status_event import TicketStatusEvent
from app.models.ticket_update_entry import TicketUpdateEntry
from app.services.mcp_grants import MCPBinding
from app.services.mcp_project_reads import MAX_CONTEXT_CHARS
from app.services.mcp_ticket_reads import (
    MCPTicketInputError, MCPTicketNotFound, TICKET_REFERENCE,
    guarded_mcp_ticket_statement,
)

DEFAULT_HISTORY_PAGE_SIZE = 10
MAX_HISTORY_PAGE_SIZE = 20
MAX_TIE_POSITION = 2_147_483_647
# Imported event labels and field names are not trusted as output.
EVENT_TYPES = (
    "ticket_created", "ticket_field_changed", "drawer_session_committed",
    "acceptance_criterion_added", "acceptance_criterion_updated",
    "acceptance_criterion_removed", "acceptance_criteria_changed",
    "subtask_added", "subtask_updated", "subtask_removed", "subtasks_changed",
    "ai_review_applied",
)
FIELD_NAMES = ("title", "description", "status", "priority", "ticket_type",
               "project_id", "ai_context_enabled")
STATUS_VALUES = tuple(status.value for status in TicketStatus)


class MCPProgressUpdate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    created_at: datetime
    imported: bool
    content: str
    truncated_fields: tuple[str, ...]


class MCPStatusTransition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    created_at: datetime
    imported: bool
    from_status: TicketStatus | None
    to_status: TicketStatus | None


class MCPActivityMetadata(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    created_at: datetime
    imported: bool
    event_type: str
    field_name: str | None


T = TypeVar("T")


class MCPHistoryPage(BaseModel, Generic[T]):
    model_config = ConfigDict(frozen=True, extra="forbid")
    ticket_reference: str
    items: tuple[T, ...]
    next_cursor: str | None


def _timestamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _cursor(ticket_reference, kind, timestamp, position):
    return f"{ticket_reference}:{kind}:{_timestamp(timestamp)}:{position}"


def _parse_cursor(value, ticket_reference, kind):
    prefix = f"{ticket_reference}:{kind}:"
    if not isinstance(value, str) or not value.startswith(prefix):
        raise MCPTicketInputError("Invalid history cursor.")
    suffix = value[len(prefix):]
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z:[1-9][0-9]{0,9}", suffix):
        raise MCPTicketInputError("Invalid history cursor.")
    try:
        stamp, raw_position = suffix.rsplit(":", 1)
        timestamp = datetime.fromisoformat(stamp[:-1] + "+00:00")
        position = int(raw_position)
    except (ValueError, OverflowError):
        raise MCPTicketInputError("Invalid history cursor.") from None
    if position > MAX_TIE_POSITION or value != _cursor(ticket_reference, kind, timestamp, position):
        raise MCPTicketInputError("Invalid history cursor.")
    return timestamp, position


def _history_rows(db, *, token, binding, ticket_reference, include_archived,
                  model, columns, kind, limit, cursor):
    parent_query = guarded_mcp_ticket_statement(
        db, token=token, binding=binding, include_archived=include_archived,
        columns=(Ticket.id.label("ticket_id"),),
    )
    if not isinstance(ticket_reference, str) or not TICKET_REFERENCE.fullmatch(ticket_reference):
        raise MCPTicketInputError("Invalid ticket reference.")
    if type(limit) is not int or not 1 <= limit <= MAX_HISTORY_PAGE_SIZE:
        raise MCPTicketInputError("Invalid page size.")
    boundary = _parse_cursor(cursor, ticket_reference, kind) if cursor is not None else None
    parent = parent_query.where(Ticket.public_id == ticket_reference).cte("eligible_ticket")
    # Resolve only the cursor's timestamp group to an internal ID boundary.
    # A missing ordinal means that group is exhausted. IDs never leave SQL.
    # The cursor remains compatible with existing timestamp/ordinal cursors.
    candidates = select(
        model.id.label("internal_id"), model.created_at.label("created_at"),
        model.imported.label("imported"), *columns,
    ).select_from(model).join(parent, model.ticket_id == parent.c.ticket_id)
    if boundary is not None:
        timestamp, position = boundary
        boundary_id = (
            select(model.id).select_from(model).join(parent, model.ticket_id == parent.c.ticket_id)
            .where(model.created_at == timestamp)
            .order_by(model.id.desc()).offset(position - 1).limit(1)
            .correlate(None).scalar_subquery()
        )
        candidates = candidates.where(or_(
            model.created_at < timestamp,
            and_(model.created_at == timestamp, model.id < boundary_id),
        ))

    # Limit the input to the window function, not merely the returned rows.
    # An ordinal needs an adjustment only for the cursor's timestamp group.
    page = candidates.order_by(model.created_at.desc(), model.id.desc()).limit(limit + 1).cte("history_page")
    ordinal = func.row_number().over(
        partition_by=page.c.created_at, order_by=page.c.internal_id.desc(),
    )
    if boundary is not None:
        ordinal = ordinal + case((page.c.created_at == timestamp, position), else_=0)
    ranked = select(
        *(column for column in page.c if column.key != "internal_id"),
        ordinal.label("position"),
    ).cte("ranked_history")
    # One statement still distinguishes authorized empty pages from hidden parents.
    rows = db.execute(select(*ranked.c).select_from(parent)
                      .outerjoin(ranked, ranked.c.position.is_not(None))
                      .order_by(ranked.c.created_at.desc(), ranked.c.position)).all()
    if not rows:
        raise MCPTicketNotFound("Ticket not found.")
    return [row for row in rows if row.position is not None]


def _page(rows, *, ticket_reference, kind, limit, item_type, convert):
    items = tuple(convert(row) for row in rows[:limit])
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = _cursor(ticket_reference, kind, last.created_at, last.position)
    return MCPHistoryPage[item_type](ticket_reference=ticket_reference, items=items,
                                     next_cursor=next_cursor)


def _update(row):
    return MCPProgressUpdate(
        created_at=row.created_at, imported=row.imported, content=row.content[:MAX_CONTEXT_CHARS],
        truncated_fields=("content",) if len(row.content) > MAX_CONTEXT_CHARS else (),
    )


def list_mcp_ticket_updates(
    db: Session, *, token: str, binding: MCPBinding, ticket_reference: str,
    limit: int = DEFAULT_HISTORY_PAGE_SIZE, cursor: str | None = None,
    include_archived: bool = False,
) -> MCPHistoryPage[MCPProgressUpdate]:
    """Read bounded progress notes under the ticket's current AI eligibility."""
    rows = _history_rows(
        db, token=token, binding=binding, ticket_reference=ticket_reference,
        include_archived=include_archived, model=TicketUpdateEntry, kind="updates",
        columns=(func.substr(TicketUpdateEntry.content, 1, MAX_CONTEXT_CHARS + 1).label("content"),),
        limit=limit, cursor=cursor,
    )
    return _page(rows, ticket_reference=ticket_reference, kind="updates", limit=limit,
                 item_type=MCPProgressUpdate, convert=_update)


def list_mcp_ticket_status_history(
    db: Session, *, token: str, binding: MCPBinding, ticket_reference: str,
    limit: int = DEFAULT_HISTORY_PAGE_SIZE, cursor: str | None = None,
    include_archived: bool = False,
) -> MCPHistoryPage[MCPStatusTransition]:
    """Read authoritative transitions, omitting free-text notes and actor data."""
    model = TicketStatusEvent
    rows = _history_rows(
        db, token=token, binding=binding, ticket_reference=ticket_reference,
        include_archived=include_archived, model=model, kind="status",
        columns=(case((model.from_status.in_(STATUS_VALUES), model.from_status)).label("from_status"),
                 case((model.to_status.in_(STATUS_VALUES), model.to_status)).label("to_status")),
        limit=limit, cursor=cursor,
    )
    return _page(rows, ticket_reference=ticket_reference, kind="status", limit=limit,
                 item_type=MCPStatusTransition, convert=lambda row: MCPStatusTransition(
                     created_at=row.created_at, imported=row.imported,
                     from_status=row.from_status, to_status=row.to_status))


def list_mcp_ticket_activity_history(
    db: Session, *, token: str, binding: MCPBinding, ticket_reference: str,
    limit: int = DEFAULT_HISTORY_PAGE_SIZE, cursor: str | None = None,
    include_archived: bool = False,
) -> MCPHistoryPage[MCPActivityMetadata]:
    """Read automatic event metadata, never historical JSON or free-text notes."""
    model = TicketActivityEvent
    rows = _history_rows(
        db, token=token, binding=binding, ticket_reference=ticket_reference,
        include_archived=include_archived, model=model, kind="activity",
        columns=(case((model.event_type.in_(EVENT_TYPES), model.event_type), else_="other").label("event_type"),
                 case((model.field_name.in_(FIELD_NAMES), model.field_name)).label("field_name")),
        limit=limit, cursor=cursor,
    )
    return _page(rows, ticket_reference=ticket_reference, kind="activity", limit=limit,
                 item_type=MCPActivityMetadata, convert=lambda row: MCPActivityMetadata(
                     created_at=row.created_at, imported=row.imported,
                     event_type=row.event_type, field_name=row.field_name))
