"""Loopback-only synthetic MCP authorization experiment; not an OAuth server."""
from dataclasses import dataclass, replace
from hashlib import sha256
from secrets import token_urlsafe
from threading import RLock
from time import time
from typing import Annotated, TypedDict
from uuid import uuid4

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import AnyHttpUrl, Field

RESOURCE = "http://127.0.0.1:8766/mcp"
# Deliberately nonexistent issuer: this is not an OAuth discovery/login test.
ISSUER = "https://synthetic-issuer.invalid/"
READ = "tickets:read"
WRITE = "tickets:write"
PROJECT_READ = "projects:read"
ALL = frozenset({READ, WRITE, PROJECT_READ})
Text = Annotated[str, Field(min_length=1, max_length=120)]
Ref = Annotated[str, Field(min_length=1, max_length=64)]
Key = Annotated[str, Field(min_length=1, max_length=64)]
READ_HINT = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE_HINT = ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                             idempotentHint=True, openWorldHint=False)


class Identity(TypedDict):
    user: str
    workspace: str
    scopes: list[str]


class ProjectView(TypedDict):
    reference: str
    public_id: str
    name: str


class TicketView(TypedDict):
    reference: str
    public_id: str
    project_reference: str
    title: str


class Projects(TypedDict):
    projects: list[ProjectView]


class Tickets(TypedDict):
    tickets: list[TicketView]


class Mutation(TypedDict):
    ticket: TicketView
    replayed: bool


@dataclass(frozen=True)
class Grant:
    grant_id: str
    user: str
    workspace: str
    scopes: frozenset[str]
    expires: int
    resource: str
    client: str = "synthetic-local-client"
    revoked: bool = False


@dataclass(frozen=True)
class Project:
    reference: str
    public_id: str
    name: str
    visible: bool = True
    archived: bool = False

    def view(self) -> ProjectView:
        return {"reference": self.reference, "public_id": self.public_id,
                "name": self.name}


@dataclass(frozen=True)
class Ticket:
    reference: str
    public_id: str
    project_reference: str
    title: str
    visible: bool = True

    def view(self) -> TicketView:
        return {"reference": self.reference, "public_id": self.public_id,
                "project_reference": self.project_reference, "title": self.title}


def digest(raw: str) -> str:
    return sha256(raw.encode()).hexdigest()


class Store:
    """All records and grants are synthetic, bounded and process-local."""

    def __init__(self, *, resource=RESOURCE, client="synthetic-local-client"):
        self.resource = resource
        self.client = client
        self.lock = RLock()
        self.users = {"user-a": True, "user-b": True}
        self.members = {("user-a", "alpha"): "owner",
                        ("user-a", "bravo"): "owner",
                        ("user-b", "bravo"): "reader"}
        self.grants: dict[str, Grant] = {}
        self.projects: dict[str, dict[str, Project]] = {}
        self.tickets: dict[str, dict[str, Ticket]] = {}
        self.replays: dict[tuple[str, str, str, str, str], tuple[tuple, TicketView]] = {}
        for workspace in ("alpha", "bravo"):
            self.projects[workspace] = {
                "PRJ-001": Project("PRJ-001", str(uuid4()), f"{workspace} project"),
                "PRJ-002": Project("PRJ-002", str(uuid4()), f"{workspace} private project", False),
                "PRJ-003": Project("PRJ-003", str(uuid4()), f"{workspace} archive", archived=True),
            }
            self.tickets[workspace] = {
                "TKT-001": Ticket("TKT-001", str(uuid4()), "PRJ-001", f"{workspace} ticket"),
                "TKT-002": Ticket("TKT-002", str(uuid4()), "PRJ-001", f"{workspace} private ticket", False),
                "TKT-003": Ticket("TKT-003", str(uuid4()), "PRJ-002", f"{workspace} private parent"),
                "TKT-004": Ticket("TKT-004", str(uuid4()), "PRJ-003", f"{workspace} archived ticket"),
            }

    def issue(self, user, workspace, scopes=ALL, *, lifetime=900, resource=None, raw=None):
        """Local fixture only. Not exposed as an MCP tool or HTTP endpoint."""
        raw = token_urlsafe(32) if raw is None else raw
        if len(raw) < 32 or not frozenset(scopes) <= ALL:
            raise ValueError("Invalid synthetic credential configuration.")
        with self.lock:
            if (user, workspace) not in self.members or not self.users.get(user):
                raise ValueError("Invalid synthetic membership.")
            key = digest(raw)
            if key in self.grants or len(self.grants) >= 64:
                raise ValueError("Invalid synthetic credential configuration.")
            self.grants[key] = Grant(str(uuid4()), user, workspace,
                                     frozenset(scopes), int(time()) + lifetime,
                                     self.resource if resource is None else resource, self.client)
        return raw

    def revoke(self, raw):
        with self.lock:
            key = digest(raw)
            self.grants[key] = replace(self.grants[key], revoked=True)

    def validate(self, raw):
        """Caller holds lock. Never fall back to a default workspace."""
        grant = self.grants.get(digest(raw))
        if (grant is None or grant.revoked or grant.expires <= time()
                or grant.resource != self.resource or grant.client != self.client
                or not self.users.get(grant.user)
                or (grant.user, grant.workspace) not in self.members
                or self.members[(grant.user, grant.workspace)] not in {"owner", "reader"}):
            return None
        return grant

    def scopes(self, grant):
        role = self.members[(grant.user, grant.workspace)]
        return grant.scopes if role == "owner" else grant.scopes - {WRITE}

    def principal(self, required=None):
        token = get_access_token()
        grant = self.validate(token.token) if token else None
        if grant is None:
            raise ToolError("Authentication required.")
        if required and required not in self.scopes(grant):
            raise ToolError("Insufficient permission.")
        return grant

    def project(self, grant, ref):
        result = next((p for p in self.projects[grant.workspace].values()
                       if ref in (p.reference, p.public_id) and p.visible), None)
        if result is None:
            raise ToolError("Project not found.")
        return result

    def ticket(self, grant, ref):
        result = next((t for t in self.tickets[grant.workspace].values()
                       if ref in (t.reference, t.public_id) and t.visible), None)
        if result is None:
            raise ToolError("Ticket not found.")
        try:
            self.project(grant, result.project_reference)
        except ToolError:
            raise ToolError("Ticket not found.") from None
        return result

    def mutate(self, grant, operation, reference, title, key):
        """Lock covers validation, mutation and replay. Synthetic writes only."""
        title = title.strip()
        if not title:
            raise ToolError("Title must not be blank.")
        if operation == "create":
            project = self.project(grant, reference)
            canonical = project.reference
        else:
            ticket = self.ticket(grant, reference)
            project = self.project(grant, ticket.project_reference)
            canonical = ticket.reference
        if project.archived:
            raise ToolError("Archived project is view-only.")
        replay_key = (grant.workspace, grant.user, grant.grant_id, operation, key)
        payload = (canonical, title)
        if replay_key in self.replays:
            old_payload, view = self.replays[replay_key]
            if old_payload != payload:
                raise ToolError("Idempotency key reused with different content.")
            # Recheck current visibility before disclosing a saved response.
            self.ticket(grant, view["public_id"])
            return {"ticket": dict(view), "replayed": True}
        if len(self.replays) >= 128:
            raise ToolError("Synthetic replay capacity reached.")
        records = self.tickets[grant.workspace]
        if operation == "create":
            if len(records) >= 32:
                raise ToolError("Synthetic ticket capacity reached.")
            number = max(int(ref.split("-")[1]) for ref in records) + 1
            ticket = Ticket(f"TKT-{number:03d}", str(uuid4()), canonical, title)
        else:
            ticket = replace(ticket, title=title)
        records[ticket.reference] = ticket
        view = ticket.view()
        self.replays[replay_key] = (payload, dict(view))
        return {"ticket": view, "replayed": False}


class Verifier:
    def __init__(self, store):
        self.store = store

    async def verify_token(self, token: str) -> AccessToken | None:
        with self.store.lock:
            grant = self.store.validate(token)
            if grant is None:
                return None
            return AccessToken(token=token, client_id=grant.client,
                               subject=grant.user, scopes=sorted(self.store.scopes(grant)),
                               expires_at=grant.expires, resource=grant.resource)


class StrictMCP(FastMCP):
    async def call_tool(self, name, arguments):
        # FastMCP v1's ordinary argument models may ignore unknown fields.
        # Reject all unrecognized top-level arguments before any mutation.
        schemas = {tool.name: tool.inputSchema for tool in await self.list_tools()}
        if name not in schemas or set(arguments) - set(schemas[name].get("properties", {})):
            raise ToolError("Unknown tool or unsupported argument.")
        return await super().call_tool(name, arguments)


def build_server(store: Store, *, issuer: str = ISSUER, external_host=None):
    security = None
    if external_host:
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[external_host], allowed_origins=["https://" + external_host])

    def scheme(*scopes):
        return {"securitySchemes": [{"type": "oauth2", "scopes": list(scopes)}]}


    mcp = StrictMCP("Telaryn synthetic authorization POC", host="127.0.0.1", port=8766,
                    stateless_http=True, json_response=True, max_request_body_size=16384,
                    token_verifier=Verifier(store), transport_security=security,
                    auth=AuthSettings(issuer_url=AnyHttpUrl(issuer),
                                      resource_server_url=AnyHttpUrl(store.resource),
                                      required_scopes=[], validate_token_resource=True))

    @mcp.tool(annotations=READ_HINT, structured_output=True, meta=scheme())
    def telaryn_whoami() -> Identity:
        """Identify only the synthetic user and workspace for this credential."""
        with store.lock:
            grant = store.principal()
            return {"user": grant.user, "workspace": grant.workspace,
                    "scopes": sorted(store.scopes(grant))}

    @mcp.tool(annotations=READ_HINT, structured_output=True, meta=scheme(PROJECT_READ))
    def telaryn_list_projects() -> Projects:
        """List visible synthetic projects in the authorized workspace."""
        with store.lock:
            grant = store.principal(PROJECT_READ)
            return {"projects": [p.view() for p in store.projects[grant.workspace].values()
                                 if p.visible]}

    @mcp.tool(annotations=READ_HINT, structured_output=True, meta=scheme(READ))
    def telaryn_list_tickets() -> Tickets:
        """List visible synthetic tickets in the authorized workspace."""
        with store.lock:
            grant = store.principal(READ)
            return {"tickets": [t.view() for t in store.tickets[grant.workspace].values()
                                if t.visible and store.projects[grant.workspace][t.project_reference].visible]}

    @mcp.tool(annotations=READ_HINT, structured_output=True, meta=scheme(READ))
    def telaryn_get_ticket(reference: Ref) -> TicketView:
        """Resolve a local or opaque ticket identifier inside the grant workspace."""
        with store.lock:
            return store.ticket(store.principal(READ), reference).view()

    @mcp.tool(annotations=WRITE_HINT, structured_output=True, meta=scheme(WRITE))
    def telaryn_create_ticket(project_reference: Ref, title: Text, idempotency_key: Key) -> Mutation:
        """Create a temporary synthetic ticket. Never use actual work data."""
        with store.lock:
            return store.mutate(store.principal(WRITE), "create",
                                project_reference, title, idempotency_key)

    @mcp.tool(annotations=WRITE_HINT, structured_output=True, meta=scheme(WRITE))
    def telaryn_update_ticket(reference: Ref, title: Text, idempotency_key: Key) -> Mutation:
        """Update a temporary synthetic ticket title; no production access."""
        with store.lock:
            return store.mutate(store.principal(WRITE), "update",
                                reference, title, idempotency_key)

    return mcp


def store_from_environment() -> Store:
    """Read and clear temporary local launcher credentials; fail closed."""
    import os
    import re

    alpha = os.environ.pop("TELARYN_POC_ALPHA_TOKEN", "")
    bravo = os.environ.pop("TELARYN_POC_BRAVO_TOKEN", "")
    if (not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", alpha)
            or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", bravo)
            or alpha == bravo):
        raise ValueError(
            "Set TELARYN_POC_ALPHA_TOKEN and TELARYN_POC_BRAVO_TOKEN "
            "to distinct random URL-safe synthetic credentials (32-256 characters)."
        )
    store = Store()
    store.issue("user-a", "alpha", raw=alpha)
    store.issue("user-b", "bravo", scopes={READ, PROJECT_READ}, raw=bravo)
    return store


if __name__ == "__main__":
    try:
        store = store_from_environment()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    print("Local synthetic experiment only. Credentials loaded; listening on loopback.")
    build_server(store).run(transport="streamable-http")
