"""Internal, privacy-filtered project reads for a future MCP transport.

No route, browser identity fallback or external provider call. The trusted
adapter supplies the credential and configured binding, never a caller
selected user/workspace/role. Each operation verifies the grant anew and
guards its scalar data query with live authorization and privacy predicates.
"""
from __future__ import annotations

from datetime import date
import re

from pydantic import BaseModel, ConfigDict
from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from app.core.time import utc_now
from app.models.identifiers import PUBLIC_ID_ALPHABET
from app.models.mcp_grant import MCPGrant
from app.models.project import Project
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.mcp_authorization import PROJECT_READ
from app.services.mcp_grants import MCPBinding, live_mcp_grant_filters, verify_mcp_grant
from app.services.workspaces import workspace_project_statement

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 50
MAX_CONTEXT_CHARS = 2000
PROJECT_REFERENCE = re.compile(
    rf"PRJ-[{PUBLIC_ID_ALPHABET}]{{4}}(?:-[{PUBLIC_ID_ALPHABET}]{{4}}){{2}}"
)


class MCPProjectInputError(ValueError):
    """Generic malformed tool input, with no submitted values."""


class MCPProjectNotFound(Exception):
    """Same outcome for absent, foreign, private or excluded archived rows."""


class MCPProjectSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    public_reference: str
    name: str
    target_date: date | None
    archived: bool


class MCPProjectDetail(MCPProjectSummary):
    description: str | None
    purpose: str | None
    why_it_matters: str | None
    truncated_fields: tuple[str, ...]


class MCPProjectPage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    projects: tuple[MCPProjectSummary, ...]
    next_cursor: str | None


def _reference(value):
    if not isinstance(value, str) or not PROJECT_REFERENCE.fullmatch(value):
        raise MCPProjectInputError("Invalid project reference.")
    return value


def _guarded_projects(db, *, token, binding, include_archived, columns):
    principal = verify_mcp_grant(db, token=token, binding=binding, required_scope=PROJECT_READ)
    if type(include_archived) is not bool:
        raise MCPProjectInputError("Invalid archive filter.")
    # Check the exact credential and live membership again in the same SQL
    # statement that returns project fields. No authorization result is cached.
    permitted = exists(select(MCPGrant.id).join(
        User, User.id == MCPGrant.user_id,
    ).join(WorkspaceMembership,
        (WorkspaceMembership.user_id == MCPGrant.user_id)
        & (WorkspaceMembership.workspace_id == MCPGrant.workspace_id),
    ).join(Workspace, Workspace.id == MCPGrant.workspace_id).where(
        *live_mcp_grant_filters(token=token, binding=binding, now=utc_now()),
        MCPGrant.user_id == principal.user_id,
        MCPGrant.workspace_id == principal.workspace_id,
        MCPGrant.scopes == " ".join(sorted(principal.scopes)),
        WorkspaceMembership.role == principal.role,
        User.account_status == "active",
    ))
    query = workspace_project_statement(principal.workspace_id, *columns).where(
        Project.ai_context_enabled.is_(True), permitted,
    )
    if not include_archived:
        query = query.where(Project.archived_at.is_(None))
    return query


_SUMMARY_COLUMNS = (Project.public_id, func.substr(Project.name, 1, 200).label("name"),
                    Project.target_date, Project.archived_at)


def _summary(row):
    return MCPProjectSummary(public_reference=row.public_id, name=row.name,
                             target_date=row.target_date, archived=row.archived_at is not None)


def list_mcp_projects(
    db: Session, *, token: str, binding: MCPBinding, limit: int = DEFAULT_PAGE_SIZE,
    cursor: str | None = None, include_archived: bool = False,
) -> MCPProjectPage:
    """Return a bounded page of eligible projects only, without hidden totals.

    The cursor is an opaque public-reference sort boundary, not an authority
    token or a lookup of the referenced record. No offset or local number.
    """
    query = _guarded_projects(db, token=token, binding=binding,
                              include_archived=include_archived, columns=_SUMMARY_COLUMNS)
    if type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
        raise MCPProjectInputError("Invalid page size.")
    if cursor is not None:
        query = query.where(Project.public_id > _reference(cursor))
    rows = db.execute(query.order_by(Project.public_id).limit(limit + 1)).all()
    projects = tuple(_summary(row) for row in rows[:limit])
    return MCPProjectPage(projects=projects,
                          next_cursor=projects[-1].public_reference if len(rows) > limit else None)


def get_mcp_project(
    db: Session, *, token: str, binding: MCPBinding, public_reference: str,
    include_archived: bool = False,
) -> MCPProjectDetail:
    """Read a single eligible project with bounded, explicit context fields."""
    fields = ("description", "purpose", "why_it_matters")
    columns = _SUMMARY_COLUMNS + tuple(
        func.substr(getattr(Project, field), 1, MAX_CONTEXT_CHARS + 1).label(field)
        for field in fields
    )
    query = _guarded_projects(db, token=token, binding=binding,
                              include_archived=include_archived, columns=columns)
    row = db.execute(query.where(Project.public_id == _reference(public_reference))).one_or_none()
    if row is None:
        raise MCPProjectNotFound("Project not found.")
    values = {field: getattr(row, field) for field in fields}
    truncated = tuple(field for field, value in values.items()
                      if value is not None and len(value) > MAX_CONTEXT_CHARS)
    return MCPProjectDetail(**_summary(row).model_dump(),
                            **{field: value[:MAX_CONTEXT_CHARS] if value is not None else None
                               for field, value in values.items()},
                            truncated_fields=truncated)
