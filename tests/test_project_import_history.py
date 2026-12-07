"""Imported history remains attributable without impersonating source users."""
from sqlalchemy import select
from app.models.project_lifecycle_event import ProjectLifecycleEvent
from app.models.project_ai_policy_event import ProjectAIPolicyEvent
from app.models.ticket_activity_event import TicketActivityEvent
from app.models.ticket_status_event import TicketStatusEvent
from app.models.ticket_update_entry import TicketUpdateEntry
from app.services.project_import import stage_project_records, stage_imported_history
from app.services.project_export import build_project_export_snapshot
from app.services.ticket_activity import list_ticket_activity
from tests.test_project_import_persistence import snapshot
from tests.test_project_import_validation import document, STAMP
from tests.test_workspace_authorization import build_authorization_client, close_authorization_client


def test_imported_history_round_trip_and_attribution():
    engine, db, client, records = build_authorization_client()
    try:
        data = document()
        entry = data["tickets"][0]
        entry["updates"] = [dict(content="Original update", author="Source author", created_at=STAMP, attachment_count=0)]
        entry["status_history"] = [{"from": "ready", "to": "done", "author": "Source author", "created_at": STAMP, "note": "Finished"}]
        entry["activity_history"] = [dict(event_type="ticket_created", actor_type="user", created_at=STAMP, new_value={"title": "Synthetic"})]
        data["lifecycle_history"] = [dict(action="life_context_changed", author="Source author", created_at=STAMP, previous_life_context="unclassified", new_life_context="work")]
        data["ai_context_policy_history"] = [dict(author="Source author", created_at=STAMP, previous_ai_context_enabled=True, new_ai_context_enabled=False)]
        parsed = snapshot(data)
        workspace_id = records["jay_project"].workspace_id
        project, pairs, mappings = stage_project_records(db, workspace_id=workspace_id, snapshot=parsed)
        stage_imported_history(db, project=project, snapshot=parsed, ticket_pairs=pairs)
        ticket = pairs[0][1]
        update = db.scalar(select(TicketUpdateEntry).where(TicketUpdateEntry.ticket_id == ticket.id))
        status = db.scalar(select(TicketStatusEvent).where(TicketStatusEvent.ticket_id == ticket.id))
        activity = db.scalar(select(TicketActivityEvent).where(TicketActivityEvent.ticket_id == ticket.id))
        lifecycle = db.scalar(select(ProjectLifecycleEvent).where(ProjectLifecycleEvent.project_id == project.id))
        policy = db.scalar(select(ProjectAIPolicyEvent).where(ProjectAIPolicyEvent.project_id == project.id))
        assert all(item.imported for item in (update, status, activity, lifecycle, policy))
        assert update.actor_user_id is None and status.actor_user_id is None
        assert lifecycle.actor_user_id is None and policy.actor_id is None
        assert activity.actor_id is None and activity.actor_type == "imported"
        assert activity.source_actor_type == "user"
        timeline = list_ticket_activity(db, ticket_id=ticket.id)
        assert len(timeline) == 3 and all(item.imported for item in timeline)
        assert {item.actor_name for item in timeline} == {None, "Source author"}
        exported = build_project_export_snapshot(db, project=project, workspace_id=workspace_id)
        restored = snapshot(exported)
        assert restored.tickets[0].updates[0].author == "Source author"
        assert restored.tickets[0].activity_history[0].actor_type == "user"
        assert restored.lifecycle_history[0].author == "Source author"
        assert restored.ai_context_policy_history[0].imported
        db.rollback()
    finally:
        close_authorization_client(engine, db)
