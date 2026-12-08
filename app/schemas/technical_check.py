"""Pydantic response schemas for automated manuscript technical check reports."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.models.technical_check import TechnicalCheckStatus


class TechnicalCheckRuleResult(BaseModel):
    """Structured outcome of a single deterministic technical or anonymity check rule."""

    rule: str
    passed: bool
    message: str
    details: dict[str, Any] | None = None


class TechnicalCheckReportResponse(BaseModel):
    """Persisted technical check report attached to a manuscript version."""

    id: int
    manuscript_id: int
    manuscript_version_id: int
    version_number: int
    status: TechnicalCheckStatus
    checks: list[TechnicalCheckRuleResult] = Field(default_factory=list)
    created_at: datetime
