"""Regression coverage for title bounds before persistence."""
import pytest
from pydantic import ValidationError
from app.schemas.ticket import TicketCreate, TicketUpdate


@pytest.mark.parametrize("schema", [TicketCreate, TicketUpdate])
def test_ticket_title_boundaries(schema):
    assert schema(title="x" * 200).title == "x" * 200
    assert schema(title="  Example  ").title == "Example"
    for title in ("x" * 201, "", "   ", None):
        with pytest.raises(ValidationError):
            schema(title=title)


def test_ticket_update_can_omit_title():
    assert "title" not in TicketUpdate(description="Updated").model_dump(exclude_unset=True)


def test_create_preserves_subtask_description():
    draft = TicketCreate(title="Example", subtasks=[{"title": "Short title", "description": "x" * 350}])
    assert draft.subtasks[0].description == "x" * 350
