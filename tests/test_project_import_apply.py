"""Approved import endpoint: exact-file authorization, atomicity, repeat safety."""
import json
from sqlalchemy import func, select
from app.models.project import Project
from app.models.ticket import Ticket
from app.services import project_import
from tests.test_project_import_validation import document, STAMP
from tests.test_workspace_authorization import ORIGIN, build_authorization_client, close_authorization_client

HEADERS = {**ORIGIN, "Content-Type": "application/json"}


def preview(client, raw):
    response = client.post("/projects/import/preview", content=raw, headers=HEADERS)
    assert response.status_code == 200
    return response.json()["approval_token"]


def apply(client, raw, token):
    return client.post("/projects/import/apply", content=raw,
                       headers={**HEADERS, "X-Project-Import-Approval": token})


def test_approved_import_and_replay():
    engine, db, client, records = build_authorization_client()
    try:
        data = document()
        raw = json.dumps(data).encode()
        token = preview(client, raw)
        assert apply(client, raw, "").status_code == 409
        assert apply(client, raw + b" ", token).status_code == 409
        response = apply(client, raw, token)
        assert response.status_code == 201
        result = response.json()
        assert result["counts"]["tickets"] == 1
        assert len(result["reference_mappings"]) == 2
        assert client.get(f"/projects/{result['project_id']}/export.json").json()["ticket_count"] == 1
        assert apply(client, raw, token).status_code == 409
        assert records["other_project"].name == "Private Other Project"
    finally:
        close_authorization_client(engine, db)


def test_failure_during_history_rolls_back_everything(monkeypatch):
    engine, db, client, records = build_authorization_client()
    try:
        raw = json.dumps(document()).encode()
        token = preview(client, raw)
        before = (db.scalar(select(func.count(Project.id))), db.scalar(select(func.count(Ticket.id))))
        def fail(*args, **kwargs):
            raise project_import.ImportConflict("Synthetic history failure.")
        monkeypatch.setattr(project_import, "stage_imported_history", fail)
        assert apply(client, raw, token).status_code == 409
        assert before == (db.scalar(select(func.count(Project.id))), db.scalar(select(func.count(Ticket.id))))
    finally:
        close_authorization_client(engine, db)


def test_preview_token_is_bound_to_session_workspace_and_file():
    raw = b"synthetic"
    from hashlib import sha256
    token = project_import.make_import_approval(session_key="session-one", workspace_id=1,
                                                digest=sha256(raw).hexdigest())
    assert project_import.verify_import_approval(token=token, session_key="session-one", workspace_id=1, raw=raw)
    assert not project_import.verify_import_approval(token=token, session_key="session-two", workspace_id=1, raw=raw)
    assert not project_import.verify_import_approval(token=token, session_key="session-one", workspace_id=2, raw=raw)
    assert not project_import.verify_import_approval(token=token, session_key="session-one", workspace_id=1, raw=b"changed")
