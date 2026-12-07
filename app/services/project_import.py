"""Plan imports and stage create-only project state inside a caller transaction."""
from __future__ import annotations

from collections import Counter
from hmac import compare_digest, new as hmac_new
from time import time
from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.acceptance_criterion import AcceptanceCriterion
from app.models.subtask import Subtask
from app.models.project import Project
from app.models.ticket import Ticket
from app.models.ticket_activity_event import TicketActivityEvent
from app.models.ticket_status_event import TicketStatusEvent
from app.models.ticket_update_entry import TicketUpdateEntry
from app.models.project_lifecycle_event import ProjectLifecycleEvent
from app.models.project_ai_policy_event import ProjectAIPolicyEvent
from app.services.ticket_export import _safe_history_value
from app.schemas.project_import import ProjectSnapshot, parse_project_export, reference_number


def build_import_preview(db: Session, *, workspace_id: int, raw: bytes) -> dict:
    snapshot = parse_project_export(raw)
    project = snapshot.project
    refs = [entry.ticket.public_reference for entry in snapshot.tickets]
    conflicts = []
    # Only report conflicts visible in the authenticated workspace. Global
    # uniqueness is enforced again on insertion, without exposing other owners.
    if db.scalar(select(Project.id).where(
        Project.workspace_id == workspace_id,
        Project.public_id == project.public_reference,
    )) is not None:
        conflicts.append("The source project reference already exists in this workspace.")
    if any(db.scalar(select(Ticket.id).where(
        Ticket.workspace_id == workspace_id, Ticket.public_id.in_(refs[offset:offset + 400]),
    ).limit(1)) is not None for offset in range(0, len(refs), 400)):
        conflicts.append("One or more source ticket references already exist in this workspace.")

    warnings = [
        "New workspace-local project and ticket references will be assigned at import time.",
        "Attachments and saved AI reviews are not included in version 1.0 exports and cannot be restored.",
        "Public reference availability is checked again during the import transaction.",
    ]
    if "private" not in project.model_fields_set or any(
        "private" not in entry.ticket.model_fields_set for entry in snapshot.tickets
    ):
        warnings.append("Missing privacy settings default to AI-context disabled.")
    counts = Counter()
    statuses = Counter()
    for entry in snapshot.tickets:
        statuses[entry.ticket.status.value] += 1
        for field in ("acceptance_criteria", "subtasks", "updates", "status_history", "activity_history"):
            counts[field] += len(getattr(entry, field))
        counts["unavailable_attachments"] += sum(update.attachment_count for update in entry.updates)
    return {
        "file_sha256": sha256(raw).hexdigest(),
        "project": {"name": project.name, "local_reference": project.local_reference,
                    "public_reference": project.public_reference, "archived": project.archived,
                    "private": project.private},
        "counts": {"tickets": len(snapshot.tickets),
                   **{field: counts[field] for field in ("acceptance_criteria", "subtasks", "updates",
                         "status_history", "activity_history", "unavailable_attachments")},
                   "lifecycle_history": len(snapshot.lifecycle_history),
                   "ai_context_policy_history": len(snapshot.ai_context_policy_history)},
        "ticket_statuses": dict(statuses),
        "conflicts": conflicts,
        "warnings": warnings,
        "can_import": not conflicts,
    }


class ImportConflict(ValueError):
    """A safe conflict message that does not disclose foreign workspace data."""


def _next_child_number(items):
    return max((reference_number(item.reference) for item in items), default=0) + 1


def stage_project_records(db: Session, *, workspace_id: int, snapshot: ProjectSnapshot):
    """Stage a new project and its current ticket state in the caller's transaction.

    This helper deliberately does not commit. The import orchestrator must also
    stage historical provenance before committing. Database uniqueness remains
    the final authority for concurrent imports and global public references.
    """
    source = snapshot.project
    refs = [entry.ticket.public_reference for entry in snapshot.tickets]
    if db.scalar(select(Project.id).where(Project.public_id == source.public_reference)) is not None:
        raise ImportConflict("A source reference is unavailable. No records were imported.")
    # Bound IN queries for SQLite and other databases with parameter limits.
    for offset in range(0, len(refs), 400):
        if db.scalar(select(Ticket.id).where(
            Ticket.public_id.in_(refs[offset:offset + 400])
        ).limit(1)) is not None:
            raise ImportConflict("A source reference is unavailable. No records were imported.")

    project = Project(
        workspace_id=workspace_id,
        public_id=source.public_reference,
        name=source.name,
        description=source.description,
        purpose=source.purpose,
        why_it_matters=source.why_it_matters,
        target_date=source.target_date,
        life_context=source.life_context,
        ai_context_enabled=not source.private,
        archived_at=source.archived_at,
        archive_reason=source.archive_reason,
        archive_reason_note=source.archive_reason_note,
        created_at=source.created_at,
        updated_at=source.updated_at,
    )
    db.add(project)
    db.flush()
    ticket_pairs = []
    mappings = [{
        "kind": "project",
        "public_reference": project.public_id,
        "source_local_reference": source.local_reference,
        "destination_local_reference": f"PRJ-{project.workspace_project_number:03d}",
    }]
    # Preserve source ordering, even when the destination has allocated numbers.
    for entry in sorted(snapshot.tickets, key=lambda item: reference_number(item.ticket.local_reference)):
        item = entry.ticket
        ticket = Ticket(
            workspace_id=workspace_id,
            project_id=project.id,
            public_id=item.public_reference,
            title=item.title,
            description=item.description,
            status=item.status,
            priority=item.priority,
            ticket_type=item.type,
            ai_context_enabled=not item.private,
            created_at=item.created_at,
            updated_at=item.updated_at,
            next_acceptance_criterion_number=_next_child_number(entry.acceptance_criteria),
            next_subtask_number=_next_child_number(entry.subtasks),
        )
        db.add(ticket)
        db.flush()
        mappings.append({
            "kind": "ticket",
            "public_reference": ticket.public_id,
            "source_local_reference": item.local_reference,
            "destination_local_reference": f"TKT-{ticket.workspace_ticket_number:03d}",
        })
        for order, child in enumerate(entry.acceptance_criteria, start=1):
            db.add(AcceptanceCriterion(
                ticket_id=ticket.id,
                reference_number=reference_number(child.reference),
                sort_order=order,
                text=child.text,
                completed=child.completed,
                deferred=child.deferred,
                deferred_reason=child.deferred_reason,
                created_at=child.created_at,
                updated_at=child.updated_at,
                completed_at=child.completed_at,
                deferred_at=child.deferred_at,
            ))
        for order, child in enumerate(entry.subtasks, start=1):
            db.add(Subtask(
                ticket_id=ticket.id,
                reference_number=reference_number(child.reference),
                sort_order=order,
                title=child.title,
                description=child.description,
                status=child.status,
                deferred_reason=child.deferred_reason,
                created_at=child.created_at,
                updated_at=child.updated_at,
                completed_at=child.completed_at,
                deferred_at=child.deferred_at,
            ))
        ticket_pairs.append((entry, ticket))
    db.flush()
    return project, ticket_pairs, mappings


def stage_imported_history(db: Session, *, project: Project, snapshot: ProjectSnapshot, ticket_pairs):
    """Stage historical records without granting them native actor authority."""
    for entry, ticket in ticket_pairs:
        for item in entry.updates:
            db.add(TicketUpdateEntry(
                ticket_id=ticket.id, content=item.content, created_at=item.created_at,
                imported=True, imported_author=item.author,
            ))
        for item in entry.status_history:
            db.add(TicketStatusEvent(
                ticket_id=ticket.id, from_status=item.from_status.value,
                to_status=item.to_status.value, note=item.note, created_at=item.created_at,
                imported=True, imported_author=item.author,
            ))
        for item in entry.activity_history:
            db.add(TicketActivityEvent(
                ticket_id=ticket.id, event_type=item.event_type, field_name=item.field,
                previous_value=_safe_history_value(item.previous_value),
                new_value=_safe_history_value(item.new_value),
                note=item.note, created_at=item.created_at, actor_type="imported",
                imported=True, source_actor_type=item.actor_type,
            ))
    for item in snapshot.lifecycle_history:
        db.add(ProjectLifecycleEvent(
            workspace_id=project.workspace_id, project_id=project.id,
            action=item.action, archive_reason=item.archive_reason,
            archive_reason_note=item.archive_reason_note,
            previous_life_context=item.previous_life_context,
            new_life_context=item.new_life_context, created_at=item.created_at,
            imported=True, imported_author=item.author,
        ))
    for item in snapshot.ai_context_policy_history:
        db.add(ProjectAIPolicyEvent(
            workspace_id=project.workspace_id, project_id=project.id,
            previous_ai_context_enabled=item.previous_ai_context_enabled,
            new_ai_context_enabled=item.new_ai_context_enabled, created_at=item.created_at,
            imported=True, imported_author=item.author,
        ))
    db.flush()


PREVIEW_LIFETIME_SECONDS = 1800


def _approval_signature(*, session_key: str, workspace_id: int, digest: str, expires: int) -> str:
    message = f"project-import-v1:{workspace_id}:{digest}:{expires}".encode()
    return hmac_new(session_key.encode(), message, "sha256").hexdigest()


def make_import_approval(*, session_key: str, workspace_id: int, digest: str) -> str:
    expires = int(time()) + PREVIEW_LIFETIME_SECONDS
    return f"{expires}." + _approval_signature(
        session_key=session_key, workspace_id=workspace_id, digest=digest, expires=expires
    )


def verify_import_approval(*, token: str, session_key: str, workspace_id: int, raw: bytes) -> bool:
    try:
        expires_text, signature = token.split(".", 1)
        expires = int(expires_text)
    except (ValueError, OverflowError):
        return False
    if not int(time()) <= expires <= int(time()) + PREVIEW_LIFETIME_SECONDS:
        return False
    expected = _approval_signature(session_key=session_key, workspace_id=workspace_id,
                                   digest=sha256(raw).hexdigest(), expires=expires)
    return signature.isascii() and compare_digest(signature, expected)


def apply_project_import(db: Session, *, workspace_id: int, raw: bytes) -> dict:
    """Revalidate and apply all supported data; never commit a partial import."""
    try:
        preview = build_import_preview(db, workspace_id=workspace_id, raw=raw)
        if not preview["can_import"]:
            raise ImportConflict("A source reference is unavailable. No records were imported.")
        snapshot = parse_project_export(raw)
        project, pairs, mappings = stage_project_records(db, workspace_id=workspace_id, snapshot=snapshot)
        stage_imported_history(db, project=project, snapshot=snapshot, ticket_pairs=pairs)
        result = {
            "project_id": project.id,
            "project": {**preview["project"], "local_reference": mappings[0]["destination_local_reference"]},
            "counts": preview["counts"],
            "ticket_statuses": preview["ticket_statuses"],
            "reference_mappings": mappings,
            "warnings": preview["warnings"],
        }
        db.commit()
        return result
    except IntegrityError:
        db.rollback()
        raise ImportConflict("A source reference or record conflicts with existing data. No records were imported.") from None
    except Exception:
        db.rollback()
        raise
