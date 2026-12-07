"""Current-state restoration and transaction boundaries for project imports."""
from sqlalchemy import func, select

from app.models.acceptance_criterion import AcceptanceCriterion
from app.models.project import Project
from app.models.subtask import Subtask
from app.models.ticket import Ticket
from app.schemas.project_import import parse_project_export
from app.services.project_import import ImportConflict, stage_project_records
from tests.test_project_import_validation import document, STAMP
from tests.test_workspace_authorization import build_authorization_client, close_authorization_client
import json
import pytest


def snapshot(data=None):
    return parse_project_export(json.dumps(data if data is not None else document()).encode())


def test_stage_preserves_state_and_child_reference_allocators():
    engine, db, client, records = build_authorization_client()
    try:
        workspace_id = records["jay_project"].workspace_id
        data = document()
        entry = data["tickets"][0]
        entry["subtasks"] = [{
            "reference": "ST-008",
            "public_reference": entry["ticket"]["public_reference"] + "-ST-008",
            "title": "Deferred synthetic work",
            "description": "First paragraph\n\nSecond paragraph",
            "status": "deferred",
            "deferred_reason": "Dependency",
            "created_at": STAMP, "updated_at": STAMP, "deferred_at": STAMP,
        }]
        project, pairs, mappings = stage_project_records(db, workspace_id=workspace_id, snapshot=snapshot(data))
        ticket = pairs[0][1]
        assert project.public_id == data["project"]["public_reference"]
        assert project.workspace_project_number != records["jay_project"].workspace_project_number
        assert ticket.status.value == "done"
        assert ticket.next_acceptance_criterion_number == 31
        assert ticket.next_subtask_number == 9
        assert mappings[1]["source_local_reference"] == "TKT-101"
        assert mappings[1]["destination_local_reference"] == f"TKT-{ticket.workspace_ticket_number:03d}"
        criterion = db.scalar(select(AcceptanceCriterion).where(AcceptanceCriterion.ticket_id == ticket.id))
        subtask = db.scalar(select(Subtask).where(Subtask.ticket_id == ticket.id))
        assert criterion.completed and criterion.reference_number == 30
        assert subtask.status.value == "deferred" and subtask.reference_number == 8
        assert subtask.description == "First paragraph\n\nSecond paragraph"
        new_criterion = AcceptanceCriterion(ticket_id=ticket.id, text="Next item")
        new_subtask = Subtask(ticket_id=ticket.id, title="Next step")
        db.add_all([new_criterion, new_subtask])
        db.flush()
        assert new_criterion.reference_number == 31
        assert new_subtask.reference_number == 9
        db.rollback()
        assert db.scalar(select(Project.id).where(Project.public_id == data["project"]["public_reference"])) is None
    finally:
        close_authorization_client(engine, db)


def test_global_reference_collision_does_not_modify_existing_records():
    engine, db, client, records = build_authorization_client()
    try:
        data = document()
        foreign = records["other_project"]
        data["project"]["public_reference"] = foreign.public_id
        data["tickets"][0]["project"]["public_reference"] = foreign.public_id
        before = db.scalar(select(func.count(Project.id)))
        with pytest.raises(ImportConflict):
            stage_project_records(db, workspace_id=records["jay_project"].workspace_id, snapshot=snapshot(data))
        assert db.scalar(select(func.count(Project.id))) == before
        assert foreign.name == "Private Other Project"
    finally:
        close_authorization_client(engine, db)


def test_rollback_restores_project_and_ticket_counts_and_allocators():
    engine, db, client, records = build_authorization_client()
    try:
        workspace_id = records["jay_project"].workspace_id
        from app.models.workspace import Workspace
        workspace = db.get(Workspace, workspace_id)
        before = (workspace.next_project_number, workspace.next_ticket_number,
                  db.scalar(select(func.count(Project.id))), db.scalar(select(func.count(Ticket.id))))
        stage_project_records(db, workspace_id=workspace_id, snapshot=snapshot())
        db.rollback()
        db.refresh(workspace)
        assert before == (workspace.next_project_number, workspace.next_ticket_number,
                          db.scalar(select(func.count(Project.id))), db.scalar(select(func.count(Ticket.id))))
    finally:
        close_authorization_client(engine, db)
