"""Pydantic schemas for SLA automation sweeps and workflow-delay monitoring."""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class WorkflowDelaySeverity(StrEnum):
    """Severity classification for SLA workflow delays."""

    WARNING = "warning"
    OVERDUE = "overdue"


class WorkflowDelayTargetType(StrEnum):
    """Entity category represented by a workflow-delay item."""

    MANUSCRIPT = "manuscript"
    EDITOR_INVITATION = "editor_invitation"
    REVIEW_INVITATION = "review_invitation"


class SlaSweepSummaryResponse(BaseModel):
    """Structured summary of automated actions executed during an SLA sweep."""

    journal_id: int | None = None
    ran_at: datetime
    reminders_sent: int = 0
    editor_invitations_expired: int = 0
    editor_reassignments_created: int = 0
    review_invitations_expired: int = 0
    reviewer_reassignments_created: int = 0
    escalations_sent: int = 0


class WorkflowDelayItem(BaseModel):
    """Flat, frontend-ready SLA delay entry for a manuscript or active invitation."""

    manuscript_id: int
    manuscript_title: str
    stage_or_status: str
    assignee_name: str | None = None
    days_elapsed: float
    sla_days: int
    days_overdue: float
    severity: WorkflowDelaySeverity
    target_type: WorkflowDelayTargetType
    target_id: int
    suggested_actions: list[str] = Field(default_factory=list)


class WorkflowDelaysResponse(BaseModel):
    """Workflow-delay monitoring dashboard payload for a journal."""

    journal_id: int
    total_warnings: int
    total_overdue: int
    items: list[WorkflowDelayItem] = Field(default_factory=list)
