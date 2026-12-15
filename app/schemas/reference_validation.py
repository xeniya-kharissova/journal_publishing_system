"""Pydantic response schemas for automated citation and reference validation reports."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.models.reference_validation import ReferenceValidationStatus


class UncitedReferenceResponse(BaseModel):
    """Bibliography entry that is never referenced by any in-text citation."""

    index: int
    label: int | None = None
    raw_text: str


class FormatMismatchResponse(BaseModel):
    """Structured citation or bibliography formatting issue."""

    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class DoiVerificationResponse(BaseModel):
    """Per-reference DOI and Crossref bibliographic metadata verification result."""

    reference_index: int
    reference_label: int | None = None
    doi: str
    doi_valid: bool | None = None
    verified_online: bool = False
    crossref_title: str | None = None
    crossref_year: int | None = None
    crossref_first_author: str | None = None
    crossref_journal: str | None = None
    metadata_checks: dict[str, bool | None] = Field(default_factory=dict)
    metadata_mismatches: list[str] = Field(default_factory=list)
    fallback_reason: str | None = None


class ReferenceValidationReportDetail(BaseModel):
    """Structured diagnostic payload persisted inside ReferenceValidationReport.report_json."""

    detected_style: str = "none"
    has_references_section: bool = False
    unmatched_in_text_citations: list[str] = Field(default_factory=list)
    uncited_references: list[UncitedReferenceResponse] = Field(default_factory=list)
    format_mismatches: list[FormatMismatchResponse] = Field(default_factory=list)
    doi_verifications: list[DoiVerificationResponse] = Field(default_factory=list)


class ReferenceValidationReportResponse(BaseModel):
    """Full citation and reference validation report returned by creation and history endpoints."""

    id: int
    manuscript_id: int
    manuscript_version_id: int
    version_number: int
    status: ReferenceValidationStatus
    in_text_citations_count: int
    references_count: int
    report: ReferenceValidationReportDetail
    checked_by_id: int | None = None
    created_at: datetime
