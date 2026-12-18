"""Pydantic response schemas for automated manuscript technical check reports."""

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from app.models.technical_check import TechnicalCheckStatus


class TechnicalCheckSeverity(StrEnum):
    """Severity level of an individual technical or research-integrity check rule."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class TechnicalCheckRuleResult(BaseModel):
    """Structured outcome of a single deterministic technical, anonymity, or integrity check rule."""

    rule: str
    passed: bool
    severity: TechnicalCheckSeverity = TechnicalCheckSeverity.ERROR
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
