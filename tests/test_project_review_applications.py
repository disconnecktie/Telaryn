"""Verify Project Review application is exact, atomic, and auditable."""

import unittest

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.db.base import Base
from app.models.project import Project
from app.models.project_review_attempt import ProjectReviewAttempt, ProjectReviewAttemptStatus
from app.models.project_review_proposal_decision import ProjectReviewProposalDecision, ProjectReviewProposalDecisionValue
from app.models.ticket import Ticket, TicketStatus
from app.models.ticket_activity_event import TicketActivityEvent
from app.services.project_review_applications import _conflicts, apply_approved_proposals, preview_application
from types import SimpleNamespace

from app.services.workspaces import get_or_create_bootstrap_workspace


EMPTY = {
    "title": None, "description": None, "priority": None, "ticket_type": None,
    "acceptance_criteria": [], "subtasks": [], "project_description": None,
    "project_purpose": None, "project_why_it_matters": None, "project_target_date": None,
}


class ProjectReviewApplicationTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.workspace = get_or_create_bootstrap_workspace(self.db)
        self.project = Project(workspace_id=self.workspace.id, name="House Projects")
        self.db.add(self.project); self.db.flush()
        self.ticket = Ticket(
            workspace_id=self.workspace.id, project_id=self.project.id, title="Build fence"
        )
        self.db.add(self.ticket); self.db.flush()
        proposal = {
            "proposal_type": "add_acceptance_criteria",
            "summary": "Define dog containment outcome.",
            "basis": "supported", "significance": "necessary",
            "evidence": [{"source_type": "ticket", "source_id": self.ticket.id,
                          "field_name": "title", "summary": "Fence ticket"}],
            "target_project_id": None, "target_ticket_id": self.ticket.id,
            "proposed_changes": {**EMPTY, "acceptance_criteria": ["Dogs remain safely contained"]},
        }
        self.attempt = ProjectReviewAttempt(
            workspace_id=self.workspace.id, project_id=self.project.id,
            requested_by_user_id=self.workspace.created_by_user_id,
            snapshot_version="a" * 64, successful_snapshot_key="a" * 64,
            status=ProjectReviewAttemptStatus.COMPLETED, provider="fake", model="fake",
            result={"outcome": "changes_proposed", "summary": "Add definition of done.",
                    "findings": [], "risks": [], "planning_guidance": [],
                    "proposals": [proposal], "recommended_focus": None},
        )
        self.db.add(self.attempt); self.db.flush()
        self.decision = ProjectReviewProposalDecision(
            review_attempt_id=self.attempt.id, workspace_id=self.workspace.id,
            project_id=self.project.id,
            decided_by_user_id=self.workspace.created_by_user_id,
            proposal_index=0, decision=ProjectReviewProposalDecisionValue.APPROVED,
        )
        self.db.add(self.decision); self.db.commit()

    def tearDown(self):
        self.db.close(); self.engine.dispose()

    def test_applies_approved_candidate_and_records_provenance(self):
        original_status = self.ticket.status
        application = apply_approved_proposals(
            self.db, attempt=self.attempt, project=self.project,
            workspace_id=self.workspace.id,
            user_id=self.workspace.created_by_user_id,
            actor_type="user", actor_id=str(self.workspace.created_by_user_id),
        )
        self.db.refresh(self.ticket); self.db.refresh(self.decision)

        self.assertEqual([item.text for item in self.ticket.acceptance_criteria],
                         ["Dogs remain safely contained"])
        self.assertEqual(self.ticket.status, original_status)
        self.assertEqual(original_status, TicketStatus.READY)
        self.assertEqual(self.decision.application_id, application.id)
        activity = self.db.scalar(select(TicketActivityEvent))
        self.assertEqual(activity.event_type, "project_review_applied")
        self.assertEqual(activity.new_value["application_id"], application.id)

    def test_duplicate_rejects_before_any_authoritative_mutation(self):
        from app.models.acceptance_criterion import AcceptanceCriterion
        self.db.add(AcceptanceCriterion(
            ticket_id=self.ticket.id, text="Dogs remain safely contained"
        ))
        self.db.commit()
        with self.assertRaises(Exception):
            apply_approved_proposals(
                self.db, attempt=self.attempt, project=self.project,
                workspace_id=self.workspace.id,
                user_id=self.workspace.created_by_user_id,
                actor_type="user", actor_id=str(self.workspace.created_by_user_id),
            )
        self.assertIsNone(self.decision.application_id)
        self.assertIsNone(self.db.scalar(select(TicketActivityEvent)))

    def test_five_independent_ticket_creations_apply_atomically(self):
        template = self.attempt.result["proposals"][0]
        proposals = [
            {**template, "proposal_type": "create_ticket",
             "summary": f"Create independent ticket {index}",
             "target_project_id": self.project.id, "target_ticket_id": None,
             "proposed_changes": {**EMPTY, "title": f"Independent ticket {index}",
                                  "description": f"Deliver outcome {index}",
                                  "priority": "medium", "ticket_type": "task"}}
            for index in range(5)
        ]
        self.attempt.result = {**self.attempt.result, "proposals": proposals}
        for index in range(1, 5):
            self.db.add(ProjectReviewProposalDecision(
                review_attempt_id=self.attempt.id, workspace_id=self.workspace.id,
                project_id=self.project.id,
                decided_by_user_id=self.workspace.created_by_user_id,
                proposal_index=index, decision=ProjectReviewProposalDecisionValue.APPROVED,
            ))
        self.db.commit()
        preview = preview_application(self.db, attempt=self.attempt)
        self.assertTrue(preview.can_apply)
        self.assertEqual(preview.conflicts, [])
        self.assertEqual(len(preview.items), 5)
        application = apply_approved_proposals(
            self.db, attempt=self.attempt, project=self.project,
            workspace_id=self.workspace.id,
            user_id=self.workspace.created_by_user_id,
            actor_type="user", actor_id=str(self.workspace.created_by_user_id),
        )
        self.assertEqual(application.proposal_indexes, list(range(5)))
        titles = set(self.db.scalars(select(Ticket.title).where(
            Ticket.project_id == self.project.id)).all())
        self.assertEqual(titles, {"Build fence"} | {
            f"Independent ticket {index}" for index in range(5)})
        self.assertFalse(preview_application(self.db, attempt=self.attempt).can_apply)

    def test_structured_creation_preserves_descriptions_and_legacy_titles(self):
        template = self.attempt.result["proposals"][0]
        self.attempt.result = {**self.attempt.result, "proposals": [{
            **template, "proposal_type": "create_ticket",
            "target_project_id": self.project.id, "target_ticket_id": None,
            "proposed_changes": {**EMPTY, "title": "Complex deliverable",
                "acceptance_criteria": ["Observable result"],
                "subtasks": [{"title": f"Step {i}", "description": f"Detail {i}"} for i in range(7)] + ["Legacy step"]},
        }]}
        self.db.commit()
        apply_approved_proposals(self.db, attempt=self.attempt, project=self.project,
            workspace_id=self.workspace.id, user_id=self.workspace.created_by_user_id,
            actor_type="user", actor_id=str(self.workspace.created_by_user_id))
        created = self.db.scalar(select(Ticket).where(Ticket.title == "Complex deliverable"))
        self.assertEqual(len(created.subtasks), 8)
        self.assertEqual(created.subtasks[6].description, "Detail 6")
        self.assertIsNone(created.subtasks[7].description)
        self.assertEqual(len(created.acceptance_criteria), 1)

    def test_conflicts_still_block_edits_to_same_existing_entity(self):
        def item(index, kind, ticket_id, changes):
            return SimpleNamespace(proposal_index=index, proposal_type=kind,
                                   target_ticket_id=ticket_id,
                                   target_project_id=self.project.id,
                                   candidate_changes=changes)

        first = item(0, "edit_ticket", self.ticket.id, {"title": "First"})
        second = item(1, "edit_ticket", self.ticket.id, {"title": "Second"})
        other = item(2, "edit_ticket", self.ticket.id + 1, {"title": "Other"})
        self.assertEqual(len(_conflicts([first, second])), 1)
        self.assertEqual(_conflicts([first, other]), [])
        project_a = item(0, "update_project_context", None, {"project_purpose": "A"})
        project_b = item(1, "update_project_context", None, {"project_purpose": "B"})
        creation = item(2, "create_ticket", None, {"title": "New"})
        self.assertEqual(len(_conflicts([project_a, project_b, creation])), 1)
        self.assertEqual(_conflicts([project_a, creation]), [])

    def test_preview_contains_exact_approved_candidate(self):
        preview = preview_application(self.db, attempt=self.attempt)
        self.assertTrue(preview.can_apply)
        self.assertEqual(preview.items[0].candidate_changes["acceptance_criteria"],
                         ["Dogs remain safely contained"])


if __name__ == "__main__":
    unittest.main()

    def test_focus_recommendation_preserves_approved_batch_but_ticket_edit_blocks(self):
        from fastapi import HTTPException
        from app.services.project_review_context import build_project_review_snapshot
        from app.services.project_review_proposal_decisions import require_current_review
        from app.services.project_review_focus import make_recommended_focus

        user_id = self.workspace.created_by_user_id
        scope = dict(workspace_id=self.workspace.id, user_id=user_id)
        snapshot = build_project_review_snapshot(self.project, db=self.db, **scope)
        self.attempt.snapshot = snapshot.model_dump(mode="json")
        self.attempt.snapshot_version = snapshot.snapshot_version
        original = self.attempt.result["proposals"][0]
        self.attempt.result = {**self.attempt.result, "proposals": [original, {
            **original, "proposal_type": "recommend_current_focus",
            "summary": "Focus on fence", "proposed_changes": EMPTY,
        }]}
        self.db.commit()
        def check(**options):
            require_current_review(self.db, attempt=self.attempt, project=self.project, **scope, **options)
        check(require_planning_state=True)
        make_recommended_focus(self.db, attempt=self.attempt, proposal_index=1, **scope)
        check()
        self.assertTrue(preview_application(self.db, attempt=self.attempt).can_apply)
        with self.assertRaises(HTTPException):
            check(require_planning_state=True)
        application = apply_approved_proposals(
            self.db, attempt=self.attempt, project=self.project, **scope,
            actor_type="user", actor_id=str(user_id),
        )
        self.assertEqual(application.proposal_indexes, [0])
        with self.assertRaises(HTTPException):
            check()
