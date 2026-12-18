"""Pydantic schemas for Volumes, Issues, Production, Publication, and Public Reader endpoints."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.publishing import IssueStatus


def _clean_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class VolumeCreateRequest(BaseModel):
    """Payload for creating a new Volume within a journal."""

    number: int = Field(..., ge=1, le=100000)
    year: int = Field(..., ge=1900, le=2200)
    title: str | None = Field(default=None, max_length=255)

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str | None) -> str | None:
        return _clean_optional_str(value)


class VolumeUpdateRequest(BaseModel):
    """Partial update payload for a journal Volume."""

    number: int | None = Field(default=None, ge=1, le=100000)
    year: int | None = Field(default=None, ge=1900, le=2200)
    title: str | None = Field(default=None, max_length=255)

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str | None) -> str | None:
        return _clean_optional_str(value)


class IssueCreateRequest(BaseModel):
    """Payload for creating a new Issue within a Volume."""

    number: int = Field(..., ge=1, le=100000)
    title: str | None = Field(default=None, max_length=255)
    status: IssueStatus = IssueStatus.DRAFT

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str | None) -> str | None:
        return _clean_optional_str(value)


class IssueUpdateRequest(BaseModel):
    """Partial update payload for a journal Issue."""

    number: int | None = Field(default=None, ge=1, le=100000)
    title: str | None = Field(default=None, max_length=255)
    status: IssueStatus | None = None

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str | None) -> str | None:
        return _clean_optional_str(value)


class IssueResponse(BaseModel):
    """Editorial representation of a journal Issue."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    volume_id: int
    number: int
    title: str | None
    status: IssueStatus
    published_at: datetime | None
    created_at: datetime
    updated_at: datetime


class VolumeResponse(BaseModel):
    """Editorial representation of a journal Volume."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    journal_id: int
    number: int
    year: int
    title: str | None
    created_at: datetime
    updated_at: datetime


class ProductionStartRequest(BaseModel):
    """Optional payload when transitioning an accepted manuscript into production."""

    note: str | None = Field(default=None, max_length=4000)
    issue_id: int | None = Field(default=None, ge=1)
    page_range: str | None = Field(default=None, max_length=64)

    @field_validator("note", "page_range")
    @classmethod
    def _clean_text(cls, value: str | None) -> str | None:
        return _clean_optional_str(value)


class ProductionUpdateRequest(BaseModel):
    """Payload for assigning or updating an accepted/in-production manuscript's issue and page range."""

    issue_id: int | None = Field(default=None, ge=1)
    page_range: str | None = Field(default=None, max_length=64)

    @field_validator("page_range")
    @classmethod
    def _clean_page_range(cls, value: str | None) -> str | None:
        return _clean_optional_str(value)


class PublishManuscriptRequest(ProductionStartRequest):
    """Optional payload when publishing a manuscript from production to published."""

    override_reason: str | None = Field(
        default=None,
        max_length=4000,
        description=(
            "Chief Editor / System Admin justification when overriding publication quality gates "
            "(such as unpaid APC invoice on an APC-enabled journal)."
        ),
    )

    @field_validator("override_reason")
    @classmethod
    def _clean_override_reason(cls, value: str | None) -> str | None:
        return _clean_optional_str(value)


class PublicIssueSummaryResponse(BaseModel):
    """Public summary of a published journal Issue."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    volume_id: int
    number: int
    title: str | None
    status: IssueStatus
    published_at: datetime | None


class PublicVolumeResponse(BaseModel):
    """Public representation of a journal Volume with its published Issues."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    journal_id: int
    number: int
    year: int
    title: str | None
    issues: list[PublicIssueSummaryResponse]


class PublicArticleAuthorResponse(BaseModel):
    """Public author metadata for a published scholarly article (data-minimized)."""

    model_config = ConfigDict(from_attributes=True)

    author_order: int
    full_name: str
    affiliation: str | None
    orcid: str | None
    is_corresponding: bool


class PublicArticleSummaryResponse(BaseModel):
    """Public summary of a published article returned in issue TOCs and search results."""

    id: int
    journal_id: int
    journal_slug: str
    journal_title: str
    title: str
    abstract: str
    keywords: list[str]
    subject_area: str | None
    doi: str | None
    published_at: datetime | None
    page_range: str | None
    issue_id: int | None
    issue_number: int | None
    volume_number: int | None
    volume_year: int | None
    authors: list[PublicArticleAuthorResponse]
    html_url: str
    pdf_url: str
    view_count: int = 0
    download_count: int = 0


class PublicArticleDetailResponse(PublicArticleSummaryResponse):
    """Full public bibliographic metadata for a published article."""

    journal_issn: str | None
    journal_publisher_name: str | None
    issue_title: str | None
    volume_id: int | None
    volume_title: str | None


class PublicIssueDetailResponse(BaseModel):
    """Public table-of-contents view for a published journal Issue."""

    id: int
    volume_id: int
    volume_number: int
    volume_year: int
    volume_title: str | None
    journal_id: int
    journal_slug: str
    journal_title: str
    number: int
    title: str | None
    status: IssueStatus
    published_at: datetime | None
    articles: list[PublicArticleSummaryResponse]
