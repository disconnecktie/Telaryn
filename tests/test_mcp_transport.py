"""Verify the actual SDK transport with synthetic persisted credentials."""
from dataclasses import replace
from datetime import timedelta

import pytest
from jsonschema import validate as validate_json_schema
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.api import mcp_transport as transport
from app.api.mcp_read_tools import TOOLS, TelarynReadMCP
from app.core.config import settings
from app.core.time import utc_now
from app.db.base import Base
from app.models.mcp_grant import MCPGrant
from app.models.mcp_security_event import MCPSecurityEvent
from app.services.mcp_security_audit import ReadToolName
from app.models.project import Project
from app.models.ticket import Ticket
from app.models.acceptance_criterion import AcceptanceCriterion
from app.models.subtask import Subtask
from app.models.ticket_update_entry import TicketUpdateEntry
from app.models.ticket_status_event import TicketStatusEvent
from app.models.ticket_activity_event import TicketActivityEvent
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_membership import WorkspaceMembership
from app.services.mcp_authorization import PROJECT_READ, TICKET_READ
from app.services.mcp_grants import MCPBinding, issue_mcp_grant, revoke_mcp_grant

ISSUER = "https://telaryn.example.test"
CLIENT = "transport-test-client"
CALLBACK = "https://client.example.test/callback"
BINDING = MCPBinding(ISSUER, CLIENT, ISSUER + "/mcp")
META = transport.METADATA_PATH
INIT = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-11-25", "capabilities": {},
               "clientInfo": {"name": "Synthetic client", "version": "1"}},
}
HEADERS = {"Accept": "application/json, text/event-stream"}
MARKER = "DO-NOT-ECHO-TRANSPORT-INPUT"


@pytest.fixture
def fixture(monkeypatch):
    for key, value in {
        "environment": "development", "mcp_oauth_dev_enabled": True,
        "mcp_transport_dev_enabled": True, "mcp_oauth_issuer": ISSUER,
        "mcp_oauth_client_id": CLIENT, "mcp_oauth_redirect_uri": CALLBACK,
        "frontend_origins": ISSUER, "session_cookie_secure": True,
    }.items():
        monkeypatch.setattr(settings, key, value)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(transport, "SessionLocal", factory)
    with Session(engine) as db:
        user = User(email="transport-owner@example.test", display_name="Owner")
        db.add(user)
        db.flush()
        workspace = Workspace(name="Transport workspace", created_by_user_id=user.id)
        db.add(workspace)
        db.flush()
        db.add(WorkspaceMembership(user_id=user.id, workspace_id=workspace.id, role="owner"))
        db.flush()
        _, projects = issue_mcp_grant(db, user_id=user.id, workspace_id=workspace.id,
                                      scopes=frozenset({PROJECT_READ}), binding=BINDING)
        _, tickets = issue_mcp_grant(db, user_id=user.id, workspace_id=workspace.id,
                                     scopes=frozenset({TICKET_READ}), binding=BINDING)
        _, foreign = issue_mcp_grant(db, user_id=user.id, workspace_id=workspace.id,
                                     scopes=frozenset({PROJECT_READ}),
                                     binding=replace(BINDING, resource=ISSUER + "/different"))
        db.commit()
    app = FastAPI(lifespan=transport.mcp_transport_lifespan)
    transport.install_mcp_transport(app)
    try:
        with TestClient(app, base_url=ISSUER) as client:
            yield client, engine, projects, tickets, foreign
    finally:
        engine.dispose()


def headers(token=None):
    return HEADERS | ({"Authorization": "Bearer " + token} if token else {})


def post(client, token=None, message=INIT, **kwargs):
    return client.post("/mcp", json=message, headers=headers(token) | kwargs)


def test_metadata_and_auth_challenge(fixture):
    client, _, _, _, _ = fixture
    response = client.get(META)
    assert response.status_code == 200
    assert response.json() == {"resource": BINDING.resource, "authorization_servers": [ISSUER],
                               "bearer_methods_supported": ["header"],
                               "scopes_supported": [PROJECT_READ, TICKET_READ]}
    assert response.headers["cache-control"] == "no-store"
    denial = post(client)
    assert denial.status_code == 401
    assert ISSUER + META in denial.headers["www-authenticate"]
    assert denial.headers["cache-control"] == "no-store"
    # A browser cookie is never an MCP credential.
    assert post(client, Cookie=settings.session_cookie_name + "=synthetic").status_code == 401


@pytest.mark.parametrize("scope", ["projects", "tickets"])
def test_initialize_and_scoped_discovery(fixture, scope):
    client, _, projects, tickets, _ = fixture
    token = projects if scope == "projects" else tickets
    response = post(client, token)
    assert response.status_code == 200, response.text
    assert response.json()["result"]["protocolVersion"] == "2025-11-25"
    assert response.json()["result"]["serverInfo"]["name"] == "Telaryn"
    assert "mcp-session-id" not in response.headers
    initialized = post(client, token, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert initialized.status_code == 202
    for method, field in (("tools/list", "tools"), ("resources/list", "resources"),
                          ("prompts/list", "prompts"), ("resources/templates/list", "resourceTemplates")):
        response = post(client, token, {"jsonrpc": "2.0", "id": 2, "method": method},
                        **{"MCP-Protocol-Version": "2025-11-25"})
        assert response.status_code == 200, response.text
        if field == "tools":
            expected_scope = PROJECT_READ if scope == "projects" else TICKET_READ
            definitions = response.json()["result"]["tools"]
            assert {item["name"] for item in definitions} == {
                tool.name for tool in TOOLS if tool.scope == expected_scope}
            for item in definitions:
                assert item["inputSchema"]["additionalProperties"] is False
                assert item["outputSchema"]["type"] == "object"
                assert item["annotations"]["readOnlyHint"] is True
                assert item["annotations"]["destructiveHint"] is False
                assert item["_meta"]["securitySchemes"] == [
                    {"type": "oauth2", "scopes": [expected_scope]}]
        else:
            assert response.json()["result"][field] == []
    assert post(client, token, {"jsonrpc": "2.0", "id": 3, "method": "ping"}).status_code == 200
    assert client.get("/mcp", headers=headers(token)).status_code == 405
    assert client.delete("/mcp", headers=headers(token)).status_code == 405


def test_invalid_or_revoked_grants(fixture):
    client, engine, projects, tickets, foreign = fixture
    for token in ("mcp_" + "a"*64, foreign):
        response = post(client, token)
        assert response.status_code == 401
        assert token not in response.text
        assert ISSUER + META in response.headers["www-authenticate"]
    with Session(engine) as db:
        revoke_mcp_grant(db, token=projects, binding=BINDING)
        grant = db.scalar(select(MCPGrant).where(MCPGrant.scopes == TICKET_READ))
        grant.issued_at = utc_now() - timedelta(hours=2)
        grant.expires_at = utc_now() - timedelta(hours=1)
        db.commit()
    assert post(client, projects).status_code == 401
    assert post(client, tickets).status_code == 401


@pytest.mark.parametrize("change", ["membership", "disabled"])
def test_live_policy(fixture, change):
    client, engine, projects, _, _ = fixture
    assert post(client, projects).status_code == 200
    with Session(engine) as db:
        if change == "membership":
            db.delete(db.scalar(select(WorkspaceMembership)))
        else:
            db.scalar(select(User)).account_status = "disabled"
        db.commit()
    assert post(client, projects).status_code == 401


@pytest.mark.parametrize("key,value", [
    ("mcp_transport_dev_enabled", False), ("mcp_oauth_dev_enabled", False),
    ("environment", "production"), ("mcp_oauth_client_id", "changed-client"),
    ("session_cookie_secure", False),
])
def test_request_gate(fixture, monkeypatch, key, value):
    client, _, projects, _, _ = fixture
    monkeypatch.setattr(settings, key, value)
    assert post(client, projects).status_code == 404
    assert client.get(META).status_code == 404


def test_disabled_at_startup_cannot_hot_enable(fixture, monkeypatch):
    _, _, projects, _, _ = fixture
    app = FastAPI(lifespan=transport.mcp_transport_lifespan)
    transport.install_mcp_transport(app)
    monkeypatch.setattr(settings, "mcp_transport_dev_enabled", False)
    with TestClient(app, base_url=ISSUER) as client:
        assert post(client, projects).status_code == 404
        monkeypatch.setattr(settings, "mcp_transport_dev_enabled", True)
        assert post(client, projects).status_code == 404
    # Fresh SDK manager is constructed on a new lifespan.
    with TestClient(app, base_url=ISSUER) as client:
        assert post(client, projects).status_code == 200


def test_host_origin_and_session_validation(fixture):
    client, _, projects, _, _ = fixture
    assert post(client, projects, Host="foreign.example.test").status_code == 404
    assert post(client, projects, Origin="https://foreign.example.test").status_code == 403
    assert post(client, projects, Origin=ISSUER).status_code == 200
    assert post(client, projects, **{"Mcp-Session-Id": MARKER}).status_code == 400
    assert client.post("/mcp?token=" + MARKER, json=INIT,
                       headers=headers(projects)).status_code == 400
    response = client.post("/mcp", json=INIT, headers=[
        ("Accept", HEADERS["Accept"]), ("Authorization", "Bearer " + projects),
        ("Authorization", "Bearer " + projects)])
    assert response.status_code == 401


@pytest.mark.parametrize("body", [
    b'{"jsonrpc":"2.0","jsonrpc":"2.0"}',
    b'[{"jsonrpc":"2.0","method":"ping","id":1}]',
    b'{"jsonrpc":"2.0","method":"initialize","id":1,"params":{"clientInfo":"DO-NOT-ECHO-TRANSPORT-INPUT"}}',
    b'{"jsonrpc":"2.0","method":"tools/call","id":1,"params":{"name":"DO-NOT-ECHO-TRANSPORT-INPUT"}}',
    b'{"jsonrpc":"2.0","method":"ping","id":true}',
    b'{"jsonrpc":"2.0","method":"ping","id":NaN}',
    b'\xff',
])
def test_sanitized_invalid_requests(fixture, body):
    client, _, projects, _, _ = fixture
    response = client.post("/mcp", content=body,
                           headers=headers(projects) | {"Content-Type": "application/json"})
    assert response.status_code == 400
    assert MARKER not in response.text


def test_body_bound_and_media(fixture):
    client, _, projects, _, _ = fixture
    assert client.post("/mcp", content=b"x"*(transport.MAX_BODY+1),
                       headers=headers(projects) | {"Content-Type": "application/json"}).status_code == 413
    assert client.post("/mcp", content=b"{}", headers=headers(projects)).status_code == 415
    assert post(client, projects, **{"Content-Encoding": "gzip"}).status_code == 415


def test_protocol_header_rejection(fixture):
    client, _, projects, _, _ = fixture
    response = post(client, projects, **{"MCP-Protocol-Version": MARKER})
    assert response.status_code == 400
    assert MARKER not in response.text


def test_application_wiring_and_response_protection(fixture, monkeypatch):
    import app.main as main_module

    _, _, projects, _, _ = fixture

    async def idle_worker(stop):
        await stop.wait()

    monkeypatch.setattr(main_module, "run_project_review_worker", idle_worker)
    monkeypatch.setattr(main_module, "run_work_intake_worker", idle_worker)
    monkeypatch.setattr(main_module, "maintenance_enabled", lambda: False)
    monkeypatch.setattr(main_module, "database_migration_state", lambda _url: "current")
    with TestClient(main_module.app, base_url=ISSUER) as client:
        response = post(client, projects)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert client.get(META).status_code == 200
        assert client.get("/health").status_code == 200
        monkeypatch.setattr(settings, "mcp_transport_dev_enabled", False)
        assert post(client, projects).status_code == 404
        assert client.get(META).status_code == 404
        assert client.get("/health").status_code == 200


VISIBLE_PROJECT = "PRJ-AAAA-AAAA-AAAA"
PRIVATE_PROJECT = "PRJ-BBBB-BBBB-BBBB"
FOREIGN_PROJECT = "PRJ-CCCC-CCCC-CCCC"
ARCHIVED_PROJECT = "PRJ-DDDD-DDDD-DDDD"
VISIBLE_TICKET = "TKT-AAAA-AAAA-AAAA"
PRIVATE_TICKET = "TKT-BBBB-BBBB-BBBB"
FOREIGN_TICKET = "TKT-CCCC-CCCC-CCCC"
ARCHIVED_TICKET = "TKT-DDDD-DDDD-DDDD"


@pytest.fixture
def work(fixture):
    client, engine, projects, tickets, _ = fixture
    with Session(engine) as db:
        user = db.scalar(select(User))
        workspace = db.scalar(select(Workspace))
        foreign = Workspace(name="Foreign workspace", created_by_user_id=user.id)
        db.add(foreign)
        db.flush()
        db.add(WorkspaceMembership(user_id=user.id, workspace_id=foreign.id, role="owner"))
        parents = [
            Project(workspace_id=workspace.id, public_id=VISIBLE_PROJECT, name="Visible project",
                    description="Project context"),
            Project(workspace_id=workspace.id, public_id=PRIVATE_PROJECT, name=MARKER,
                    ai_context_enabled=False),
            Project(workspace_id=foreign.id, public_id=FOREIGN_PROJECT, name=MARKER),
            Project(workspace_id=workspace.id, public_id=ARCHIVED_PROJECT, name="Archived project",
                    archived_at=utc_now()),
        ]
        db.add_all(parents)
        db.flush()
        for parent, reference in zip(parents, (VISIBLE_TICKET, PRIVATE_TICKET, FOREIGN_TICKET, ARCHIVED_TICKET)):
            ticket = Ticket(workspace_id=parent.workspace_id, project_id=parent.id, public_id=reference,
                            title="Visible ticket" if reference == VISIBLE_TICKET else MARKER)
            db.add(ticket)
            db.flush()
            db.add_all([
                AcceptanceCriterion(ticket_id=ticket.id, reference_number=1, text="Criterion"),
                Subtask(ticket_id=ticket.id, reference_number=1, title="Subtask"),
                TicketUpdateEntry(ticket_id=ticket.id, content="x"*2500),
                TicketStatusEvent(ticket_id=ticket.id, from_status="ready", to_status="done", note=MARKER),
                TicketActivityEvent(ticket_id=ticket.id, event_type="ticket_created",
                                    actor_id=MARKER, new_value={"private": MARKER}),
            ])
        _, both = issue_mcp_grant(db, user_id=user.id, workspace_id=workspace.id,
                                  scopes=frozenset({PROJECT_READ, TICKET_READ}), binding=BINDING)
        db.commit()
    return client, engine, projects, tickets, both


def call(client, token, name, arguments=None):
    response = post(client, token, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                    "params": {"name": name, "arguments": arguments if arguments is not None else {}}})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def success(client, token, name, arguments=None):
    import json
    result = call(client, token, name, arguments)
    assert not result["isError"], result
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    assert MARKER not in result["content"][0]["text"]
    return result["structuredContent"]


@pytest.mark.parametrize("name,args,field,expected", [
    ("list_projects", {}, "projects", [{"public_reference": VISIBLE_PROJECT, "name": "Visible project",
                                       "target_date": None, "archived": False}]),
    ("get_project", {"public_reference": VISIBLE_PROJECT}, "description", "Project context"),
    ("list_tickets", {"project_reference": VISIBLE_PROJECT}, "next_cursor", None),
    ("get_ticket", {"public_reference": VISIBLE_TICKET}, "title", "Visible ticket"),
    ("list_acceptance_criteria", {"ticket_reference": VISIBLE_TICKET}, "next_cursor", None),
    ("get_acceptance_criterion", {"ticket_reference": VISIBLE_TICKET,
                                  "public_reference": VISIBLE_TICKET + "-AC-001"}, "text", "Criterion"),
    ("list_subtasks", {"ticket_reference": VISIBLE_TICKET}, "next_cursor", None),
    ("get_subtask", {"ticket_reference": VISIBLE_TICKET,
                    "public_reference": VISIBLE_TICKET + "-ST-001"}, "title", "Subtask"),
    ("list_ticket_updates", {"ticket_reference": VISIBLE_TICKET}, "next_cursor", None),
    ("list_ticket_status_history", {"ticket_reference": VISIBLE_TICKET}, "next_cursor", None),
    ("list_ticket_activity_history", {"ticket_reference": VISIBLE_TICKET}, "next_cursor", None),
])
def test_every_read_adapter(work, name, args, field, expected):
    client, engine, _, _, both = work
    payload = success(client, both, "telaryn_" + name, args)
    assert payload[field] == expected
    definition = next(tool.definition() for tool in TOOLS if tool.name == "telaryn_" + name)
    validate_json_schema(payload, definition.outputSchema)
    if name == "list_tickets":
        assert [row["public_reference"] for row in payload["tickets"]] == [VISIBLE_TICKET]
    if name in {"list_tickets", "get_ticket"}:
        with Session(engine) as db:
            number = db.scalar(select(Ticket.workspace_ticket_number).where(Ticket.public_id == VISIBLE_TICKET))
        ticket = payload["tickets"][0] if name == "list_tickets" else payload
        assert ticket["display_reference"] == f"TKT-{number:03d}"
    if name == "list_acceptance_criteria":
        assert [row["text"] for row in payload["acceptance_criteria"]] == ["Criterion"]
    if name == "list_subtasks":
        assert [row["title"] for row in payload["subtasks"]] == ["Subtask"]
    if name == "list_ticket_updates":
        assert payload["items"][0]["content"] == "x"*2000
        assert payload["items"][0]["truncated_fields"] == ["content"]
    if name == "list_ticket_status_history":
        assert payload["items"][0]["to_status"] == "done"
    if name == "list_ticket_activity_history":
        assert payload["items"][0]["event_type"] == "ticket_created"


def test_both_scopes_and_cache_isolation(work):
    client, _, projects, tickets, both = work
    message = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    for token, count in ((both, 11), (projects, 2), (tickets, 9), (both, 11)):
        response = post(client, token, message)
        assert response.status_code == 200
        assert len(response.json()["result"]["tools"]) == count
    assert call(client, projects, "telaryn_list_tickets")["isError"]
    assert call(client, tickets, "telaryn_list_projects")["isError"]
    assert not call(client, both, "telaryn_list_tickets")["isError"]


@pytest.mark.parametrize("arguments", [
    {"limit": True}, {"limit": "1"}, {"limit": 1.5}, {"limit": 51}, {"include_archived": 1},
    {"workspace_id": 1}, {"user_id": 1}, {"token": MARKER}, {"cursor": MARKER},
    {"status": "DONE"}, {"project_reference": "PRJ-001"},
])
def test_invalid_arguments_fail_closed(work, arguments):
    client, _, _, tickets, _ = work
    response = call(client, tickets, "telaryn_list_tickets", arguments)
    assert response["isError"] and "structuredContent" not in response
    assert response["content"][0]["text"] == "Invalid tool arguments."


@pytest.mark.parametrize("name,arguments", [
    ("get_project", {"public_reference": PRIVATE_PROJECT}),
    ("get_project", {"public_reference": FOREIGN_PROJECT}),
    ("get_ticket", {"public_reference": PRIVATE_TICKET}),
    ("get_ticket", {"public_reference": FOREIGN_TICKET}),
    ("get_ticket", {"public_reference": ARCHIVED_TICKET}),
    ("list_acceptance_criteria", {"ticket_reference": PRIVATE_TICKET}),
    ("get_subtask", {"ticket_reference": FOREIGN_TICKET, "public_reference": FOREIGN_TICKET + "-ST-001"}),
    ("list_ticket_updates", {"ticket_reference": PRIVATE_TICKET}),
    ("list_ticket_status_history", {"ticket_reference": FOREIGN_TICKET}),
    ("list_ticket_activity_history", {"ticket_reference": PRIVATE_TICKET}),
])
def test_hidden_resources_uniformly_denied(work, name, arguments):
    client, _, _, _, both = work
    result = call(client, both, "telaryn_" + name, arguments)
    assert result["isError"]
    assert result["content"][0]["text"] == "Resource not found."


def test_archive_opt_in_and_pagination(work):
    client, _, projects, tickets, _ = work
    first = success(client, projects, "telaryn_list_projects", {"limit": 1, "include_archived": True})
    assert len(first["projects"]) == 1 and first["next_cursor"]
    second = success(client, projects, "telaryn_list_projects",
                     {"limit": 1, "include_archived": True, "cursor": first["next_cursor"]})
    assert [row["public_reference"] for row in first["projects"] + second["projects"]] == [
        VISIBLE_PROJECT, ARCHIVED_PROJECT]
    assert second["next_cursor"] is None
    archived = call(client, tickets, "telaryn_get_ticket",
                    {"public_reference": ARCHIVED_TICKET, "include_archived": True})
    assert not archived["isError"] and archived["structuredContent"]["project_archived"]


def test_service_rechecks_after_transport_authentication(work, monkeypatch):
    client, engine, _, tickets, _ = work
    original = TelarynReadMCP._invoke

    def revoke_before_call(self, tool, token, arguments):
        with Session(engine) as db:
            revoke_mcp_grant(db, token=token, binding=BINDING)
            db.commit()
        return original(self, tool, token, arguments)

    monkeypatch.setattr(TelarynReadMCP, "_invoke", revoke_before_call)
    response = call(client, tickets, "telaryn_get_ticket", {"public_reference": VISIBLE_TICKET})
    assert response["isError"]
    assert response["content"][0]["text"] == "Tool unavailable or insufficient permission."


def test_unexpected_exception_is_sanitized(work, monkeypatch, caplog):
    client, _, _, tickets, _ = work

    def fail(*_args, **_kwargs):
        raise RuntimeError(MARKER)

    monkeypatch.setattr(TelarynReadMCP, "_invoke", fail)
    response = call(client, tickets, "telaryn_list_tickets")
    assert response["isError"] and response["content"][0]["text"] == "Tool execution failed."
    assert MARKER not in caplog.text


def test_unsupported_tool_call_envelope(work):
    client, _, _, tickets, _ = work
    for params in (
        {"name": MARKER}, {"name": "telaryn_create_ticket", "arguments": {}},
        {"name": "telaryn_list_tickets", "arguments": []},
        {"name": "telaryn_list_tickets", "task": {"ttl": 10}},
        {"name": "telaryn_list_tickets", "workspace": 1},
    ):
        response = post(client, tickets, {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": params})
        assert response.status_code == 400 and MARKER not in response.text


def read_audits(engine):
    with Session(engine) as db:
        return db.scalars(select(MCPSecurityEvent).where(MCPSecurityEvent.event == "read_tool")
                          .order_by(MCPSecurityEvent.id)).all()


def test_audit_registry_matches_tools():
    assert {name.value for name in ReadToolName} == {tool.name for tool in TOOLS}


def test_durable_metadata_only_audit(work):
    client, engine, projects, tickets, both = work
    with Session(engine) as db:
        user_id = db.scalar(select(User.id))
        grants = {g.scopes: (g.id, g.workspace_id) for g in db.scalars(select(MCPGrant)
                  .where(MCPGrant.resource == BINDING.resource))}
    for token, tool, args in (
        (projects, "telaryn_list_projects", {}),
        (tickets, "telaryn_get_ticket", {"public_reference": VISIBLE_TICKET}),
        (projects, "telaryn_list_tickets", {}),
        (tickets, "telaryn_list_tickets", {"cursor": MARKER}),
        (both, "telaryn_get_ticket", {"public_reference": PRIVATE_TICKET}),
    ):
        call(client, token, tool, args)
    rows = read_audits(engine)
    assert [r.tool_outcome for r in rows] == ["success", "success", "access_denied",
                                             "invalid_arguments", "not_found"]
    assert [r.tool_name for r in rows] == ["telaryn_list_projects", "telaryn_get_ticket",
                                          "telaryn_list_tickets", "telaryn_list_tickets",
                                          "telaryn_get_ticket"]
    for row, scope in zip(rows, (PROJECT_READ, TICKET_READ, PROJECT_READ, TICKET_READ,
                                "projects:read tickets:read")):
        assert (row.grant_id, row.workspace_id) == grants[scope]
        assert row.subject_user_id == user_id and row.client_id == CLIENT
        assert row.actor_kind == "public_client" and row.actor_user_id is None
        assert row.consent_id is None and row.code_id is None and row.affected_count == 1
        data = repr({col.name: getattr(row, col.name) for col in row.__table__.columns})
        assert all(value not in data for value in (MARKER, VISIBLE_TICKET, PRIVATE_TICKET,
                                                    projects, tickets, both))
    # Discovery and invalid credentials are not attributed tool calls.
    post(client, both, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert post(client, "mcp_" + "a"*64, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                "params": {"name": "telaryn_list_projects"}}).status_code == 401
    assert len(read_audits(engine)) == 5


def test_revoked_grant_call_still_attributed(work, monkeypatch):
    client, engine, _, tickets, _ = work
    original = TelarynReadMCP._invoke
    with Session(engine) as db:
        grant_id = db.scalar(select(MCPGrant.id).where(MCPGrant.scopes == TICKET_READ,
                                                       MCPGrant.resource == BINDING.resource))
    def revoke(self, tool, token, arguments):
        with Session(engine) as db:
            revoke_mcp_grant(db, token=token, binding=BINDING)
            db.commit()
        return original(self, tool, token, arguments)
    monkeypatch.setattr(TelarynReadMCP, "_invoke", revoke)
    assert call(client, tickets, "telaryn_list_tickets")["isError"]
    row, = read_audits(engine)
    assert row.grant_id == grant_id and row.tool_outcome == "access_denied"


def test_audit_commit_failure_withholds_data(work, monkeypatch, caplog):
    client, engine, _, tickets, _ = work
    original_commit = Session.commit
    def fail_audit_commit(self):
        if self.info.get("audit_test"):
            raise RuntimeError(MARKER)
        return original_commit(self)
    import app.api.mcp_read_tools as adapters
    original_record = adapters.record_mcp_security_event
    def record(db, **kwargs):
        original_record(db, **kwargs)
        db.info["audit_test"] = True
    monkeypatch.setattr(adapters, "record_mcp_security_event", record)
    monkeypatch.setattr(Session, "commit", fail_audit_commit)
    result = call(client, tickets, "telaryn_get_ticket", {"public_reference": VISIBLE_TICKET})
    assert result["isError"] and "structuredContent" not in result
    assert result["content"][0]["text"] == "Tool execution failed."
    assert MARKER not in caplog.text
    assert not read_audits(engine)


def test_unexpected_failure_is_attributed(work, monkeypatch):
    client, engine, _, tickets, _ = work
    def fail(*args):
        raise RuntimeError(MARKER)
    monkeypatch.setattr(TelarynReadMCP, "_invoke", fail)
    assert call(client, tickets, "telaryn_list_tickets")["isError"]
    row, = read_audits(engine)
    assert row.tool_outcome == "unexpected_failure"


def test_global_rate_limit_precedes_authentication(fixture, monkeypatch):
    from app.services.mcp_resource_limits import TokenBudget

    client, _, projects, _, _ = fixture
    clock = [0.0]
    runtime = client.app.state.mcp_transport
    runtime.request_budget = TokenBudget(burst=2, per_minute=60, max_keys=1,
                                         clock=lambda: clock[0])
    assert post(client).status_code == 401
    assert client.get(META).status_code == 200

    def unexpected_auth(*args):
        raise AssertionError("Throttled request reached grant lookup.")

    with monkeypatch.context() as patch:
        patch.setattr(transport.GrantVerifier, "_verify", unexpected_auth)
        response = post(client, projects)
        assert response.status_code == 429
        assert response.headers["retry-after"] == "1"
        assert response.headers["cache-control"] == "no-store"
    clock[0] = 1
    assert post(client, projects).status_code == 200


def test_subject_budget_shared_across_credentials(work, monkeypatch):
    client, engine, projects, tickets, both = work
    import app.api.mcp_read_tools as adapters
    from app.services.mcp_resource_limits import TokenBudget

    clock = [0.0]
    budget = TokenBudget(burst=2, per_minute=60, max_keys=4, clock=lambda: clock[0])
    # Replace the bound method at the class so this existing server uses
    # a small deterministic budget, without depending on real time.
    original = adapters.TokenBudget.admit
    def admit(self, key):
        if self.max_keys == adapters.MAX_SUBJECT_BUCKETS:
            return original(budget, key)
        return original(self, key)
    monkeypatch.setattr(adapters.TokenBudget, "admit", admit)

    assert not call(client, projects, "telaryn_list_projects")["isError"]
    assert not call(client, tickets, "telaryn_list_tickets")["isError"]
    response = call(client, both, "telaryn_list_tickets")
    assert response["isError"] and response["content"][0]["text"] == "Tool rate exceeded. Retry after 1 seconds."
    assert len(read_audits(engine)) == 2
    clock[0] = 1
    assert not call(client, both, "telaryn_list_tickets")["isError"]
    assert len(read_audits(engine)) == 3


@pytest.mark.parametrize("phase", ["read", "audit"])
def test_late_result_withheld(work, monkeypatch, phase):
    import app.api.mcp_read_tools as adapters

    client, engine, _, tickets, _ = work
    clock = [0.0]
    monkeypatch.setattr(adapters, "monotonic", lambda: clock[0])
    attribute = "_invoke" if phase == "read" else "_audit"
    original = getattr(TelarynReadMCP, attribute)

    def delayed(*args, **kwargs):
        result = original(*args, **kwargs)
        clock[0] = adapters.TOOL_DEADLINE_SECONDS + 1
        return result

    monkeypatch.setattr(TelarynReadMCP, attribute, delayed)
    response = call(client, tickets, "telaryn_get_ticket", {"public_reference": VISIBLE_TICKET})
    assert response["isError"] and "structuredContent" not in response
    assert response["content"][0]["text"] == "Tool execution timed out."
    row, = read_audits(engine)
    assert row.tool_outcome == ("timeout" if phase == "read" else "success")


@pytest.mark.parametrize("code", ["57014", "55P03", "pool"])
def test_database_timeout_is_sanitized_and_audited(work, monkeypatch, code, caplog):
    from sqlalchemy.exc import DBAPIError, TimeoutError as PoolTimeoutError

    client, engine, _, tickets, _ = work

    class DriverFailure(Exception):
        sqlstate = code

    def fail(*args):
        if code == "pool":
            raise PoolTimeoutError(MARKER)
        raise DBAPIError("SELECT " + MARKER, {}, DriverFailure(MARKER))

    monkeypatch.setattr(TelarynReadMCP, "_invoke", fail)
    response = call(client, tickets, "telaryn_list_tickets")
    assert response["isError"] and response["content"][0]["text"] == "Tool execution timed out."
    assert MARKER not in caplog.text
    row, = read_audits(engine)
    assert row.tool_outcome == "timeout"


def test_credential_lookup_outage_is_retryable(fixture, monkeypatch, caplog):
    from sqlalchemy.exc import TimeoutError as PoolTimeoutError

    client, engine, projects, _, _ = fixture

    def fail(*args, **kwargs):
        raise PoolTimeoutError(MARKER)

    monkeypatch.setattr(transport, "verify_mcp_transport_attribution", fail)
    response = post(client, projects)
    assert response.status_code == 503
    assert response.headers["retry-after"] == "2"
    assert response.headers["cache-control"] == "no-store"
    assert MARKER not in response.text and MARKER not in caplog.text
    assert not read_audits(engine)
