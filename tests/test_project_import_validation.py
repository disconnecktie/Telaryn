"""Synthetic fixtures for the read-only project import contract."""
import copy
import json

import pytest

from app.schemas.project_import import (
    ImportValidationError, MAX_IMPORT_BYTES, parse_project_export, reference_number,
)

STAMP = "2026-01-01T12:00:00Z"
PROJECT = "PRJ-2345-6789-ABCD"
TICKET = "TKT-2345-6789-ABCD"


def document():
    identity = dict(local_reference="PRJ-001", public_reference=PROJECT,
                    name="Synthetic project", archived=False)
    ticket = dict(local_reference="TKT-101", public_reference=TICKET,
                  title="Synthetic ticket", status="done", priority="high",
                  type="development", private=False, created_at=STAMP, updated_at=STAMP)
    child = dict(reference="AC-030", public_reference=TICKET + "-AC-030",
                 text="Verify result", completed=True, deferred=False,
                 created_at=STAMP, updated_at=STAMP, completed_at=STAMP)
    return dict(schema="atlas.project-export", schema_version="1.0",
                ticket_schema_version="1.0", exported_at=STAMP,
                project=dict(identity, created_at=STAMP, updated_at=STAMP,
                             private=False, life_context="work"),
                ticket_count=1, tickets=[
                    dict(schema="atlas.ticket-export", schema_version="1.0",
                         exported_at=STAMP, ticket=ticket, project=identity,
                         acceptance_criteria=[child], subtasks=[], updates=[],
                         status_history=[], activity_history=[])],
                lifecycle_history=[], ai_context_policy_history=[])


def parse(value):
    return parse_project_export(json.dumps(value).encode())


def test_preserves_references_and_state():
    result = parse(document())
    assert result.project.life_context == "work"
    assert result.tickets[0].ticket.status.value == "done"
    criterion = result.tickets[0].acceptance_criteria[0]
    assert criterion.completed
    assert reference_number(criterion.reference) == 30


def test_missing_privacy_defaults_to_disabled_ai_context():
    data = document()
    del data["project"]["private"]
    del data["tickets"][0]["ticket"]["private"]
    result = parse(data)
    assert result.project.private and result.tickets[0].ticket.private


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(schema_version="2.0"),
    lambda d: d.update(ticket_count=2),
    lambda d: d["project"].update(workspace_id=1),
    lambda d: d["project"].update(archived=True),
    lambda d: d["tickets"][0]["project"].update(public_reference="PRJ-AAAA-BBBB-CCCC"),
    lambda d: d["tickets"][0]["ticket"].update(status="unknown"),
    lambda d: d["tickets"][0]["ticket"].update(private="false"),
    lambda d: d["tickets"][0]["acceptance_criteria"][0].update(public_reference="wrong"),
    lambda d: d["tickets"][0]["ticket"].update(local_reference="TKT-000"),
    lambda d: d["tickets"][0]["ticket"].update(title="   "),
    lambda d: d["tickets"][0]["ticket"].update(created_at="2026-01-01T12:00:00"),
    lambda d: d["tickets"][0]["ticket"].update(description="bad\x00text"),
])
def test_rejects_invalid_contract(mutate):
    data = document()
    mutate(data)
    with pytest.raises(ImportValidationError):
        parse(data)


def test_duplicate_ticket_and_child_references_rejected():
    data = document()
    data["tickets"].append(copy.deepcopy(data["tickets"][0]))
    data["ticket_count"] = 2
    with pytest.raises(ImportValidationError):
        parse(data)
    data = document()
    children = data["tickets"][0]["acceptance_criteria"]
    children.append(copy.deepcopy(children[0]))
    with pytest.raises(ImportValidationError):
        parse(data)


@pytest.mark.parametrize("raw", [b"", b"not json", b'{"x":1,"x":2}', b'{"x":NaN}', b"[" * 100 + b"]" * 100])
def test_rejects_malformed_and_ambiguous_json(raw):
    with pytest.raises(ImportValidationError):
        parse_project_export(raw)


def test_rejects_oversized_upload():
    with pytest.raises(ImportValidationError):
        parse_project_export(b" " * (MAX_IMPORT_BYTES + 1))


def test_validation_error_does_not_echo_source_content():
    data = document()
    data["tickets"][0]["ticket"]["status"] = "private source text"
    with pytest.raises(ImportValidationError) as error:
        parse(data)
    assert "private source text" not in str(error.value)


def test_supports_150_tickets_with_history():
    data = document()
    template = data["tickets"][0]
    alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    data["tickets"] = []
    for i in range(150):
        entry = copy.deepcopy(template)
        public = f"TKT-2345-6789-AB{alphabet[i // len(alphabet)]}{alphabet[i % len(alphabet)]}"
        entry["ticket"].update(local_reference=f"TKT-{i+1:03d}", public_reference=public)
        entry["acceptance_criteria"][0]["public_reference"] = public + "-AC-030"
        entry["activity_history"] = [dict(event_type="ticket_created", actor_type="user",
                                          created_at=STAMP, new_value={"title": "Synthetic"})] * 40
        data["tickets"].append(entry)
    data["ticket_count"] = 150
    assert len(parse(data).tickets) == 150
