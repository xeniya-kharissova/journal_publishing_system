"""Admin and Chief Editor SLA automation trigger endpoints."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.adapters.email import EmailAdapter
from app.api.deps import get_current_user, get_email_adapter
from app.core.database import get_db
from app.models.user import User
from app.schemas.sla import SlaSweepSummaryResponse
from app.services import sla_service

router = APIRouter(prefix="/admin/automation", tags=["SLA Automation"])


@router.post(
    "/run-sweep",
    response_model=SlaSweepSummaryResponse,
    summary="Trigger an idempotent SLA automation sweep (System Admin or Journal Chief Editor)",
)
def run_automation_sweep(
    journal_id: int | None = Query(
        default=None,
        ge=1,
        description=(
            "Optional journal scope. System Admins may omit to sweep all journals; "
            "journal Chief Editors must supply their own journal_id."
        ),
    ),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    email_adapter: EmailAdapter = Depends(get_email_adapter),
) -> SlaSweepSummaryResponse:
    """Execute one idempotent SLA sweep (reminders, invitation expiry/reassignment, and escalations)."""
    return sla_service.run_sla_sweep_for_user(
        db,
        current_user=current_user,
        email_adapter=email_adapter,
        journal_id=journal_id,
    )
