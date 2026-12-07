"""Read-only validation for the version 1.0 portable project format.

Import is intentionally separate from ordinary create/update schemas: the
source contains immutable references, timestamps and historical attribution.
No caller-supplied database IDs or authenticated actor IDs are accepted.
"""
from __future__ import annotations

import json
from datetime import date
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, StrictBool,
    StringConstraints, ValidationError, model_validator,
)

from app.models.ticket import TicketPriority, TicketStatus, TicketType
from app.models.subtask import SubtaskStatus

MAX_IMPORT_BYTES = 20 * 1024 * 1024
MAX_IMPORT_TICKETS = 1000
MAX_JSON_DEPTH = 40
MAX_JSON_NODES = 2_000_000

Name = Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=r"\S")]
ProjectRef = Annotated[str, StringConstraints(pattern=r"^PRJ-[0-9]{3,10}$")]
TicketRef = Annotated[str, StringConstraints(pattern=r"^TKT-[0-9]{3,10}$")]
ProjectPublicRef = Annotated[str, StringConstraints(pattern=r"^PRJ-[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{4}(?:-[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{4}){2}$")]
TicketPublicRef = Annotated[str, StringConstraints(pattern=r"^TKT-[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{4}(?:-[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{4}){2}$")]
CriterionRef = Annotated[str, StringConstraints(pattern=r"^AC-[0-9]{3,10}$")]
SubtaskRef = Annotated[str, StringConstraints(pattern=r"^ST-[0-9]{3,10}$")]
LifeContext = Literal["work", "volunteer", "personal", "unclassified"]
ArchiveReason = Literal["completed", "superseded", "cancelled", "test_development", "other"]


class ImportValidationError(ValueError):
    """Safe, content-free explanation for an invalid import."""


class ExportRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProjectIdentity(ExportRecord):
    local_reference: ProjectRef
    public_reference: ProjectPublicRef
    name: Name
    archived: StrictBool


class ProjectRecord(ProjectIdentity):
    description: str | None = None
    purpose: str | None = None
    why_it_matters: str | None = None
    target_date: date | None = None
    life_context: LifeContext = "unclassified"
    private: StrictBool = True
    archived_at: AwareDatetime | None = None
    archive_reason: ArchiveReason | None = None
    archive_reason_note: str | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @model_validator(mode="after")
    def check_archive(self):
        if self.archived != (self.archived_at is not None):
            raise ValueError("Archive state and timestamp disagree.")
        return self


class TicketRecord(ExportRecord):
    local_reference: TicketRef
    public_reference: TicketPublicRef
    title: Name
    description: str | None = None
    status: TicketStatus
    priority: TicketPriority
    type: TicketType
    private: StrictBool = True
    created_at: AwareDatetime
    updated_at: AwareDatetime


class ChildRecord(ExportRecord):
    public_reference: str
    created_at: AwareDatetime
    updated_at: AwareDatetime
    completed_at: AwareDatetime | None = None
    deferred_at: AwareDatetime | None = None
    deferred_reason: str | None = None


class CriterionRecord(ChildRecord):
    reference: CriterionRef
    text: Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
    completed: StrictBool
    deferred: StrictBool


class SubtaskRecord(ChildRecord):
    reference: SubtaskRef
    title: Name
    description: str | None = None
    status: SubtaskStatus


class HistoricalRecord(ExportRecord):
    imported: StrictBool = False
    created_at: AwareDatetime
    author: str | None = None


class UpdateRecord(HistoricalRecord):
    content: str
    attachment_count: Annotated[int, Field(strict=True, ge=0)] = 0


class StatusRecord(HistoricalRecord):
    from_status: TicketStatus = Field(alias="from")
    to_status: TicketStatus = Field(alias="to")
    note: str | None = None


class ActivityRecord(ExportRecord):
    imported: StrictBool = False
    event_type: Annotated[str, StringConstraints(min_length=1, max_length=50)]
    field: Annotated[str, StringConstraints(max_length=50)] | None = None
    previous_value: JsonValue = None
    new_value: JsonValue = None
    note: str | None = None
    actor_type: Annotated[str, StringConstraints(min_length=1, max_length=30)]
    created_at: AwareDatetime


class LifecycleRecord(HistoricalRecord):
    action: Literal["archived", "restored", "archive_classified", "life_context_changed"]
    archive_reason: ArchiveReason | None = None
    archive_reason_note: str | None = None
    previous_life_context: LifeContext | None = None
    new_life_context: LifeContext | None = None


class PolicyRecord(HistoricalRecord):
    previous_ai_context_enabled: StrictBool
    new_ai_context_enabled: StrictBool


def reference_number(reference: str) -> int:
    number = int(reference.rsplit("-", 1)[1])
    # Leave room for the next allocated number in a signed SQL INTEGER.
    if not 1 <= number < 2_147_483_647:
        raise ValueError("Reference number outside supported range.")
    return number


def unique_numbers(references: list[str]) -> None:
    numbers = [reference_number(ref) for ref in references]
    if len(numbers) != len(set(numbers)):
        raise ValueError("Duplicate local references.")


class TicketSnapshot(ExportRecord):
    schema_name: Literal["atlas.ticket-export"] = Field(alias="schema")
    schema_version: Literal["1.0"]
    exported_at: AwareDatetime
    ticket: TicketRecord
    project: ProjectIdentity
    acceptance_criteria: list[CriterionRecord]
    subtasks: list[SubtaskRecord]
    updates: list[UpdateRecord]
    status_history: list[StatusRecord]
    activity_history: list[ActivityRecord]

    @model_validator(mode="after")
    def check_children(self):
        for items in (self.acceptance_criteria, self.subtasks):
            unique_numbers([item.reference for item in items])
            for item in items:
                if item.public_reference != f"{self.ticket.public_reference}-{item.reference}":
                    raise ValueError("Child reference does not match its parent ticket.")
        return self


class ProjectSnapshot(ExportRecord):
    schema_name: Literal["atlas.project-export"] = Field(alias="schema")
    schema_version: Literal["1.0"]
    ticket_schema_version: Literal["1.0"]
    exported_at: AwareDatetime
    project: ProjectRecord
    ticket_count: Annotated[int, Field(strict=True, ge=0, le=MAX_IMPORT_TICKETS)]
    tickets: Annotated[list[TicketSnapshot], Field(max_length=MAX_IMPORT_TICKETS)]
    lifecycle_history: list[LifecycleRecord]
    ai_context_policy_history: list[PolicyRecord]

    @model_validator(mode="after")
    def check_relationships(self):
        reference_number(self.project.local_reference)
        if self.ticket_count != len(self.tickets):
            raise ValueError("Ticket count does not match the supplied records.")
        unique_numbers([entry.ticket.local_reference for entry in self.tickets])
        public_refs = [entry.ticket.public_reference for entry in self.tickets]
        if len(public_refs) != len(set(public_refs)):
            raise ValueError("Duplicate public ticket references.")
        for entry in self.tickets:
            if (
                entry.project.public_reference != self.project.public_reference
                or entry.project.local_reference != self.project.local_reference
            ):
                raise ValueError("Ticket belongs to a different source project.")
        return self


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ImportValidationError("Duplicate JSON object keys are not supported.")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ImportValidationError("Non-finite JSON numbers are not supported.")


def _check_complexity(root):
    # Iterative traversal avoids recursive processing of untrusted input.
    stack = [(root, 0)]
    nodes = 0
    while stack:
        value, depth = stack.pop()
        nodes += 1
        if depth > MAX_JSON_DEPTH or nodes > MAX_JSON_NODES:
            raise ImportValidationError("Import JSON exceeds supported complexity.")
        if isinstance(value, dict):
            stack.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, list):
            stack.extend((item, depth + 1) for item in value)
        elif isinstance(value, str):
            # PostgreSQL text/JSON cannot store NUL or unpaired surrogates.
            if "\x00" in value:
                raise ImportValidationError("Import contains unsupported text characters.")
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise ImportValidationError("Import contains unsupported text characters.") from None


def parse_project_export(raw: bytes) -> ProjectSnapshot:
    """Validate without side effects or reflecting private input in errors."""
    if not raw or len(raw) > MAX_IMPORT_BYTES:
        raise ImportValidationError("Import must be a nonempty JSON file of at most 20 MiB.")
    try:
        document = json.loads(
            raw.decode("utf-8-sig"),
            object_pairs_hook=_unique_object,
            parse_constant=_invalid_constant,
        )
        _check_complexity(document)
        return ProjectSnapshot.model_validate(document)
    except ImportValidationError:
        raise
    except ValidationError as exc:
        # Avoid exposing input values, arbitrary keys or Pydantic error URLs.
        raise ImportValidationError(
            f"Project export is incompatible or invalid ({exc.error_count()} validation errors)."
        ) from None
    except (ValueError, RecursionError, OverflowError):
        raise ImportValidationError("Import is not supported UTF-8 JSON.") from None
