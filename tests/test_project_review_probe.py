"""Synthetic CSV coverage probe. Only explicit script execution with --live calls OpenAI."""

import json
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

from app.ai.factory import get_ai_provider
from app.ai.openai_provider import OpenAIProvider
from app.core.config import settings
from app.schemas.project_review import ProjectReviewSnapshotRead


REQUIREMENTS = (
    "Export all matching rows across pages.",
    "Exclude rows hidden by the current filter.",
    "Preserve the active sort order.",
    "Include only visible columns.",
    "Match the displayed column order.",
    "Write the column labels as the first row.",
    "Encode non-ASCII characters in UTF-8.",
    "Quote fields containing commas.",
    "Double embedded quotation marks.",
    "Preserve line breaks inside quoted fields.",
    "Return a header-only CSV when no rows match.",
    "On export failure show a retry action without downloading a partial file.",
)


def snapshot():
    timestamp = "2026-12-15T00:00:00Z"
    return ProjectReviewSnapshotRead.model_validate({
        "project": {"id": 1, "name": "CSV export", "updated_at": timestamp,
                    "purpose": "Implement CSV download from an existing results table.",
                    "description": "Approved release requirements:\n" + "\n".join(REQUIREMENTS)},
        "generated_at": timestamp, "snapshot_version": "a" * 64,
        "work_overview": {"project_id": 1, "generated_at": timestamp, "tickets": {},
                          "acceptance_criteria": {}, "subtasks": {}},
        "context_policy": {"recent_activity_limit": 10},
    })


def counts(payload):
    return [(len(p["proposed_changes"]["acceptance_criteria"]),
             len(p["proposed_changes"]["subtasks"])) for p in payload["proposals"]]


def probe(provider):
    """Compare only counts before and after validation. Never print credentials or headers."""
    create = provider.client.responses.create
    metrics = {}

    def observe(**options):
        start = monotonic()
        response = create(**options)
        metrics.update(seconds=round(monotonic() - start, 2), model=options["model"],
                       effort=options["reasoning"]["effort"], timeout=options["timeout"],
                       input_tokens=response.usage.input_tokens, output_tokens=response.usage.output_tokens)
        if response.status == "completed":
            metrics["raw"] = counts(json.loads(response.output_text))
        return response

    with patch.object(provider.client.responses, "create", side_effect=observe):
        result = provider.review_project(snapshot()).model_dump(mode="json")
    metrics["validated"] = counts(result)
    return metrics, result


def test_csv_review_preserves_every_supplied_criterion():
    with patch("app.ai.openai_provider.OpenAI"):
        provider = OpenAIProvider("test", "test-model", 45, 3500, "low")
    changes = dict(title="Export CSV", description="Export matching records.", priority="medium",
                   ticket_type="development", acceptance_criteria=list(REQUIREMENTS), subtasks=[],
                   project_description=None, project_purpose=None,
                   project_why_it_matters=None, project_target_date=None)
    proposal = dict(proposal_type="create_ticket", summary="Build export", basis="supported",
                    significance="necessary", target_project_id=1, target_ticket_id=None,
                    evidence=[dict(source_type="project_field", source_id=1,
                                   field_name="description", summary="Export requirements")],
                    proposed_changes=changes)
    payload = dict(outcome="changes_proposed", summary="CSV", findings=[], risks=[],
                   planning_guidance=[], proposals=[proposal], recommended_focus=None)
    response = SimpleNamespace(status="completed", output_text=json.dumps(payload),
                               usage=SimpleNamespace(input_tokens=100, output_tokens=200))
    with patch.object(provider.client.responses, "create", return_value=response) as request:
        metrics, result = probe(provider)
    request.assert_called_once()
    assert metrics["raw"] == metrics["validated"] == [(12, 0)]
    assert result["proposals"][0]["proposed_changes"]["acceptance_criteria"] == list(REQUIREMENTS)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", required=True,
                        help="Send one synthetic CSV review to the configured OpenAI provider.")
    parser.parse_args()
    if settings.environment != "development" or settings.ai_provider.lower().strip() != "openai":
        parser.error("Requires development settings with the OpenAI provider.")
    metrics, result = probe(get_ai_provider())
    print(json.dumps(metrics))
    for proposal in result["proposals"]:
        print(json.dumps(proposal["proposed_changes"], indent=2))
    print(result["summary"])
