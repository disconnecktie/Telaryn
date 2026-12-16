"""Fail-closed workspace policy for a future authenticated MCP adapter.

This is not a credential verifier or a route. Callers must first verify
a server-issued grant and obtain its immutable user/workspace/scopes.
Never populate these arguments from MCP tool input or browser cookies.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership


PROJECT_READ = "projects:read"
TICKET_READ = "tickets:read"
READ_SCOPES = frozenset({PROJECT_READ, TICKET_READ})
# The application currently implements the owner role only. Future roles
# require explicit policy review; do not inherit the synthetic reader role.
ROLE_SCOPES = {"owner": READ_SCOPES}


class MCPAccessDenied(Exception):
    """Uniform, non-revealing policy denial for the future adapter."""


@dataclass(frozen=True)
class MCPReadPrincipal:
    """An internal policy result, not a bearer credential or browser session."""

    user_id: int
    workspace_id: int
    role: str
    scopes: frozenset[str]


def mcp_pilot_allows(user_id: int, workspace_id: int) -> bool:
    """Deployment eligibility; never substitutes for current membership or scopes."""
    if (type(user_id) is not int or user_id <= 0
            or type(workspace_id) is not int or workspace_id <= 0):
        return False
    if settings.environment == "development":
        return True
    return (settings.environment == "production"
            and (user_id, workspace_id) in settings.mcp_production_pilot_pairs)


def require_mcp_read_access(
    db: Session,
    *,
    user_id: int,
    workspace_id: int,
    granted_scopes: frozenset[str],
    required_scope: str,
) -> MCPReadPrincipal:
    """Check an already verified grant against current authoritative membership.

    No default workspace, legacy bootstrap, fake AuthSession or implicit
    role elevation is permitted. Use a fresh request transaction for every
    invocation. This check is not grant verification or durable revocation.
    """
    if (
        type(user_id) is not int or user_id <= 0
        or type(workspace_id) is not int or workspace_id <= 0
        or not isinstance(granted_scopes, frozenset)
        or not granted_scopes
        or not granted_scopes <= READ_SCOPES
        or not isinstance(required_scope, str)
        or required_scope not in granted_scopes
        or not mcp_pilot_allows(user_id, workspace_id)
    ):
        raise MCPAccessDenied("MCP access denied.")

    # Select the current scalar role rather than a cached ORM relationship.
    # A missing user/workspace/membership or disabled user has the same denial.
    role = db.scalar(
        select(WorkspaceMembership.role)
        .join(User, User.id == WorkspaceMembership.user_id)
        .join(Workspace, Workspace.id == WorkspaceMembership.workspace_id)
        .where(
            WorkspaceMembership.user_id == user_id,
            WorkspaceMembership.workspace_id == workspace_id,
            User.account_status == "active",
        )
    )
    allowed = ROLE_SCOPES.get(role, frozenset())
    if not granted_scopes <= allowed:
        raise MCPAccessDenied("MCP access denied.")
    return MCPReadPrincipal(user_id, workspace_id, role, granted_scopes)
