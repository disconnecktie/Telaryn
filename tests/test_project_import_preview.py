"""Authenticated, read-only project import preview."""
import json
from sqlalchemy import func, select

from app.models.project import Project
from app.models.ticket import Ticket
from tests.test_project_import_validation import document
from tests.test_workspace_authorization import (
    ORIGIN, build_authorization_client, close_authorization_client,
)


def test_preview_is_read_only_and_detects_workspace_conflicts():
    engine, db, client, records = build_authorization_client()
    try:
        before = (db.scalar(select(func.count(Project.id))), db.scalar(select(func.count(Ticket.id))))
        data = document()
        headers = {**ORIGIN, "Content-Type": "application/json"}
        response = client.post("/projects/import/preview", content=json.dumps(data), headers=headers)
        assert response.status_code == 200
        result = response.json()
        assert result["can_import"]
        assert result["counts"]["tickets"] == 1
        assert result["counts"]["acceptance_criteria"] == 1
        assert result["ticket_statuses"] == {"done": 1}
        assert len(result["file_sha256"]) == 64
        assert response.headers["cache-control"] == "private, no-store"
        assert before == (db.scalar(select(func.count(Project.id))), db.scalar(select(func.count(Ticket.id))))

        public = records["jay_project"].public_id
        data["project"]["public_reference"] = public
        data["tickets"][0]["project"]["public_reference"] = public
        result = client.post("/projects/import/preview", content=json.dumps(data), headers=headers).json()
        assert not result["can_import"]
        assert result["conflicts"]
    finally:
        close_authorization_client(engine, db)


def test_preview_does_not_disclose_foreign_workspace_reference_matches():
    engine, db, client, records = build_authorization_client()
    try:
        data = document()
        public = records["other_project"].public_id
        data["project"]["public_reference"] = public
        data["tickets"][0]["project"]["public_reference"] = public
        response = client.post("/projects/import/preview", json=data, headers=ORIGIN)
        assert response.status_code == 200
        assert response.json()["conflicts"] == []
        assert "Private Other Project" not in response.text
    finally:
        close_authorization_client(engine, db)


def test_preview_rejects_invalid_files_and_unauthenticated_calls():
    engine, db, client, records = build_authorization_client()
    try:
        assert client.post("/projects/import/preview", json={"schema": "wrong"}, headers=ORIGIN).status_code == 422
        assert client.post("/projects/import/preview", content="not json", headers=ORIGIN).status_code == 415
        client.cookies.clear()
        assert client.post("/projects/import/preview", json=document(), headers=ORIGIN).status_code == 401
    finally:
        close_authorization_client(engine, db)
