"""Read-only project import planning. Never reserve numbers or write records."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.project import Project
from app.models.ticket import Ticket
from app.schemas.project_import import ProjectSnapshot, parse_project_export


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
    if refs and db.scalar(select(Ticket.id).where(
        Ticket.workspace_id == workspace_id, Ticket.public_id.in_(refs),
    ).limit(1)) is not None:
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
