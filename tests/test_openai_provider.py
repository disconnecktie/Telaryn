"""Verify OpenAI requests remain structured, concise, and output-bounded."""

import json

from app.ai.context import WorkContext
from app.schemas.work_intake import WorkIntakeSnapshot
from app.ai import openai_provider


class _FakeResponse:
    def __init__(self, output_text: str):
        self.output_text = output_text


class _FakeResponses:
    def __init__(self):
        self.options = None

    def create(self, **options):
        self.options = options
        additions = [
            {"text": f"Criterion {index}", "basis": "inferred"}
            for index in range(6)
        ]
        revisions = [
            {
                "source_index": 0,
                "suggested_text": f"Revision {index}",
                "rationale": "Make the outcome measurable.",
                "basis": "inferred",
            }
            for index in range(6)
        ]
        return _FakeResponse(json.dumps({
            "suggested_title": None,
            "suggested_description": None,
            "suggested_priority": None,
            "suggested_ticket_type": None,
            "reasoning_summary": "Concise review.",
            "missing_information": [],
            "recommendations": [],
            "acceptance_criteria": additions,
            "suggested_subtasks": [{"title": f"Step {i}", "description": "Implementation detail", "basis": "inferred"} for i in range(8)],
            "subtask_revisions": [],
            "acceptance_criteria_revisions": revisions,
        }))


class _FakeOpenAI:
    def __init__(self, **options):
        self.options = options
        self.responses = _FakeResponses()


def test_openai_review_is_schema_constrained_concise_and_bounded(monkeypatch):
    monkeypatch.setattr(openai_provider, "OpenAI", _FakeOpenAI)
    provider = openai_provider.OpenAIProvider(
        api_key="test-key",
        model="test-model",
        timeout_seconds=45,
        max_output_tokens=3500,
        reasoning_effort="low",
    )

    result = provider.review_ticket(
        WorkContext(
            title="Review a structured ticket",
            description=None,
            project_name=None,
            status="ready",
            priority="medium",
            ticket_type="task",
        )
    )

    options = provider.client.responses.options
    assert options["reasoning"] == {"effort": "low"}
    assert options["store"] is False
    assert options["max_output_tokens"] == 3500
    assert options["text"]["verbosity"] == "low"
    assert options["text"]["format"]["type"] == "json_schema"
    assert options["text"]["format"]["strict"] is True
    assert len(result.acceptance_criteria) == 6
    assert result.acceptance_criteria[0].basis.value == "inferred"
    assert len(result.acceptance_criteria_revisions) == 6
    assert len(result.suggested_subtasks) == 8
    assert result.suggested_subtasks[7].description == "Implementation detail"
    assert "zero subtasks" in options["instructions"]
    assert "zero subtasks" in openai_provider.PROJECT_REVIEW_INSTRUCTIONS


class _FakeWorkIntakeResponses:
    def __init__(self):
        self.options = None

    def create(self, **options):
        self.options = options
        return _FakeResponse(json.dumps({
            "action": "needs_clarification",
            "summary": "More context is needed.",
            "rationale": "The request does not identify a bounded outcome.",
            "confidence": "low",
            "target_project_id": None,
            "target_ticket_id": None,
            "proposed_project": None,
            "proposed_tickets": [],
            "proposed_ticket_changes": None,
            "questions": ["What outcome should this work achieve?"],
            "is_provisional": True,
            "clarification_prompt": "Answer one focused question to improve this proposal.",
        }))


def _assert_openai_strict_objects(schema):
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            assert schema.get("additionalProperties") is False
            assert set(schema.get("required", [])) == set(schema.get("properties", {}))
        for value in schema.values():
            _assert_openai_strict_objects(value)
    elif isinstance(schema, list):
        for value in schema:
            _assert_openai_strict_objects(value)


def test_work_intake_uses_a_fully_required_strict_provider_schema(monkeypatch):
    monkeypatch.setattr(openai_provider, "OpenAI", _FakeOpenAI)
    provider = openai_provider.OpenAIProvider(
        api_key="test-key",
        model="test-model",
        timeout_seconds=45,
        max_output_tokens=3500,
        reasoning_effort="low",
    )
    provider.client.responses = _FakeWorkIntakeResponses()

    result = provider.propose_work_intake(
        WorkIntakeSnapshot(source_text="Help shape this work", projects=[], tickets=[])
    )

    options = provider.client.responses.options
    schema = options["text"]["format"]["schema"]
    _assert_openai_strict_objects(schema)
    assert options["store"] is False
    assert result.action == "needs_clarification"
    assert result.questions == ["What outcome should this work achieve?"]


def test_work_intake_instructions_make_structure_scope_driven():
    instructions = openai_provider.WORK_INTAKE_INSTRUCTIONS

    assert "Choose each count from the actual scope" in instructions
    assert "Acceptance criteria describe independently verifiable completion outcomes" in instructions
    assert "Subtasks describe concrete actions" in instructions
    assert "they are not slots to fill" in instructions
    assert "Do not add an item merely to represent a label" in instructions


class _FakeOversizedWorkIntakeResponses:
    def create(self, **options):
        ticket = {
            "title": "Bounded deliverable",
            "description": None,
            "priority": "medium",
            "ticket_type": "task",
            "project_id": None,
            "acceptance_criteria": [
                {"text": f"Criterion {index}", "basis": "inferred"}
                for index in range(8)
            ],
            "subtasks": [
                {"text": f"Subtask {index}", "basis": "recommended"}
                for index in range(8)
            ],
        }
        return _FakeResponse(json.dumps({
            "action": "create_tickets",
            "summary": "Split the work.",
            "rationale": "The source contains multiple deliverables.",
            "confidence": "medium",
            "target_project_id": None,
            "target_ticket_id": None,
            "proposed_project": None,
            "proposed_tickets": [ticket for _ in range(9)],
            "proposed_ticket_changes": None,
            "questions": [f"Question {index}?" for index in range(7)],
            "is_provisional": True,
            "clarification_prompt": "Answer what you can to improve this proposal.",
        }))


def test_work_intake_safely_bounds_valid_provider_lists(monkeypatch):
    monkeypatch.setattr(openai_provider, "OpenAI", _FakeOpenAI)
    provider = openai_provider.OpenAIProvider(
        api_key="test-key",
        model="test-model",
        timeout_seconds=45,
        max_output_tokens=3500,
        reasoning_effort="low",
    )
    provider.client.responses = _FakeOversizedWorkIntakeResponses()

    result = provider.propose_work_intake(
        WorkIntakeSnapshot(source_text="Plan several deliverables", projects=[], tickets=[])
    )

    assert len(result.proposed_tickets) == 8
    assert len(result.questions) == 5
    assert all(len(ticket.acceptance_criteria) == 7 for ticket in result.proposed_tickets)
    assert all(len(ticket.subtasks) == 7 for ticket in result.proposed_tickets)


def test_ticket_review_allows_zero_subtasks_and_rejects_excess(monkeypatch):
    import pytest
    from app.ai.base import AIProviderInvalidResponseError

    monkeypatch.setattr(openai_provider, "OpenAI", _FakeOpenAI)
    provider = openai_provider.OpenAIProvider(
        api_key="test-key", model="test-model", timeout_seconds=45,
        max_output_tokens=3500, reasoning_effort="low",
    )
    context = WorkContext(title="Rename a label", description=None, project_name=None,
                          status="ready", priority="medium", ticket_type="task")
    original = provider.client.responses.create
    def response_with_count(count):
        def create(**options):
            data = json.loads(original(**options).output_text)
            data["suggested_subtasks"] = [
                {"title": f"Step {i}", "description": None, "basis": "inferred"}
                for i in range(count)
            ]
            return _FakeResponse(json.dumps(data))
        return create
    provider.client.responses.create = response_with_count(0)
    assert provider.review_ticket(context).suggested_subtasks == []
    provider.client.responses.create = response_with_count(21)
    with pytest.raises(AIProviderInvalidResponseError, match="defensive limit"):
        provider.review_ticket(context)


def test_project_review_accepts_more_than_five_proposals_and_uses_own_budget(monkeypatch):
    from types import SimpleNamespace
    from app.ai.project_review import ProjectReviewResult, MAX_PROJECT_REVIEW_PROPOSALS
    from app.ai.base import AIProviderIncompleteReviewError
    import pytest

    monkeypatch.setattr(openai_provider, "OpenAI", _FakeOpenAI)
    provider = openai_provider.OpenAIProvider("test-key", "test-model", 45, 3500, "low")
    proposal = {
        "proposal_type": "add_subtasks", "summary": "Add work", "basis": "recommended",
        "significance": "important", "evidence": [{"source_type": "ticket", "source_id": 1,
        "field_name": None, "summary": "Missing work"}], "target_project_id": 1,
        "target_ticket_id": 1, "proposed_changes": {
            "title": None, "description": None, "priority": None, "ticket_type": None,
            "acceptance_criteria": [], "subtasks": [{"title": "Step", "description": "Work"}],
            "project_description": None, "project_purpose": None,
            "project_why_it_matters": None, "project_target_date": None,
        },
    }
    payload = {"outcome": "changes_proposed", "summary": "Review", "findings": [],
               "risks": [], "planning_guidance": [], "proposals": [proposal] * 8,
               "recommended_focus": None}
    options = {}
    def create(**kwargs):
        options.update(kwargs)
        return SimpleNamespace(status="completed", output_text=json.dumps(payload))
    monkeypatch.setattr(provider.client.responses, "create", create)
    snapshot = SimpleNamespace(model_dump_json=lambda: "{}")
    assert len(provider.review_project(snapshot).proposals) == 8
    assert options["max_output_tokens"] == 16000
    assert "not a quota" in options["instructions"]
    payload["proposals"] = [proposal] * (MAX_PROJECT_REVIEW_PROPOSALS + 1)
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        ProjectReviewResult.model_validate(payload)
    monkeypatch.setattr(provider.client.responses, "create", lambda **kwargs: SimpleNamespace(status="incomplete", output_text="{}"))
    with pytest.raises(AIProviderIncompleteReviewError):
        provider.review_project(snapshot)


def test_project_review_decomposes_deliverables_without_ticket_prompt_anchors():
    instructions = openai_provider.PROJECT_REVIEW_INSTRUCTIONS
    assert "Assess each proposed ticket independently" in instructions
    assert "distinct observable outcomes" in instructions
    assert "zero subtasks" in instructions
    assert "force counts to match or differ" in instructions
    assert "explicit deferrals" in instructions
    assert "mark the review partial" in instructions
    assert "five" not in instructions.lower()
    assert openai_provider.DECOMPOSITION_GUIDANCE not in instructions


def test_project_review_preserves_independent_child_counts(monkeypatch):
    from types import SimpleNamespace

    import pytest
    from app.ai.base import AIProviderInvalidResponseError
    from app.ai.decomposition import MAX_REVIEW_CHILD_ITEMS

    monkeypatch.setattr(openai_provider, "OpenAI", _FakeOpenAI)
    provider = openai_provider.OpenAIProvider("test-key", "test-model", 45, 3500, "low")
    counts = [(1, 0), (2, 4), (7, 3), (3, 9), (5, 5), (MAX_REVIEW_CHILD_ITEMS, 1)]
    proposals = []
    for index, (criteria, steps) in enumerate(counts):
        proposals.append({
            "proposal_type": "create_ticket", "summary": f"Deliverable {index}",
            "basis": "recommended", "significance": "important",
            "evidence": [{"source_type": "project_field", "source_id": 1,
                          "field_name": "purpose", "summary": "Project scope"}],
            "target_project_id": 1, "target_ticket_id": None,
            "proposed_changes": {
                "title": f"Deliverable {index}", "description": "Scoped work",
                "priority": None, "ticket_type": "development",
                "acceptance_criteria": [f"Outcome {i}" for i in range(criteria)],
                "subtasks": [{"title": f"Step {i}", "description": None} for i in range(steps)],
                "project_description": None, "project_purpose": None,
                "project_why_it_matters": None, "project_target_date": None,
            },
        })
    payload = {"outcome": "changes_proposed", "summary": "Review", "findings": [],
               "risks": [], "planning_guidance": [], "proposals": proposals,
               "recommended_focus": None}
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(status="completed", output_text=json.dumps(payload))

    monkeypatch.setattr(provider.client.responses, "create", create)
    snapshot = SimpleNamespace(model_dump_json=lambda: "{}")
    result = provider.review_project(snapshot)
    assert len(calls) == 1
    assert calls[0]["instructions"] == openai_provider.PROJECT_REVIEW_INSTRUCTIONS
    changes = [item.proposed_changes for item in result.proposals]
    assert [(len(c.acceptance_criteria), len(c.subtasks)) for c in changes] == counts

    first = proposals[0]["proposed_changes"]
    for field, value in (("acceptance_criteria", "Outcome"), ("subtasks", {"title": "Step", "description": None})):
        with monkeypatch.context() as patch:
            patch.setitem(first, field, [value] * (MAX_REVIEW_CHILD_ITEMS + 1))
            with pytest.raises(AIProviderInvalidResponseError):
                provider.review_project(snapshot)


def test_project_settings_are_isolated_from_ticket_requests(monkeypatch):
    from types import SimpleNamespace
    from app.ai import factory
    from app.core.config import Settings

    monkeypatch.setenv("PROJECT_REVIEW_REASONING_EFFORT", "medium")
    monkeypatch.setenv("PROJECT_REVIEW_TIMEOUT_SECONDS", "225")
    config = Settings(_env_file=None, ai_provider="openai", openai_api_key="test",
                      ai_request_timeout_seconds=45, ai_review_reasoning_effort="low",
                      project_review_running_lease_seconds=180)
    assert config.effective_project_review_lease_seconds == 255
    assert config.project_review_running_lease_seconds == 180
    config.project_review_running_lease_seconds = 300
    assert config.effective_project_review_lease_seconds == 300
    monkeypatch.setattr(factory, "settings", config)
    monkeypatch.setattr(openai_provider, "OpenAI", _FakeOpenAI)
    provider = factory.get_ai_provider()
    assert provider.client.options["timeout"] == 45
    assert provider.client.options["max_retries"] == 0
    requests = []
    original = provider.client.responses.create

    def create(**options):
        requests.append(options)
        if options["text"]["format"]["name"] == "atlas_project_review":
            return _FakeResponse(json.dumps({
                "outcome": "no_material_concerns", "summary": "OK", "findings": [],
                "risks": [], "planning_guidance": [], "proposals": [], "recommended_focus": None,
            }))
        return original(**options)

    monkeypatch.setattr(provider.client.responses, "create", create)
    provider.review_project(SimpleNamespace(model_dump_json=lambda: "{}"))
    provider.review_ticket(WorkContext(title="Test", description=None, project_name=None,
                                       status="ready", priority="medium", ticket_type="task"))
    project, ticket = requests
    assert project["timeout"] == 225
    assert project["reasoning"] == {"effort": "medium"}
    assert "timeout" not in ticket
    assert ticket["reasoning"] == {"effort": "low"}
