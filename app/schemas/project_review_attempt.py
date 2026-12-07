"""API contracts for persisted Project Review attempts."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, ValidationError, computed_field
from app.schemas.project_review import ProjectReviewSnapshotRead, proposal_applicability_version

from app.ai.project_review import ProjectReviewResult
from app.models.project_review_attempt import ProjectReviewAttemptStatus


class ProjectReviewAttemptRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    snapshot_version: str
    review_reference: str | None
    status: ProjectReviewAttemptStatus
    provider: str
    model: str
    result: ProjectReviewResult | None
    safe_error_category: str | None
    duration_ms: int | None
    excluded_private_tickets: list[dict] | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None

    # Retained snapshot stays server-side; only its derived fingerprint is serialized.
    snapshot: dict | None = Field(default=None, exclude=True, repr=False)

    @computed_field
    @property
    def applicability_version(self) -> str | None:
        if self.snapshot is None:
            return None
        try:
            return proposal_applicability_version(ProjectReviewSnapshotRead.model_validate(self.snapshot))
        except ValidationError:
            return None
