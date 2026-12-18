"""Pydantic schemas for Chief Editor journal analytics and article engagement metrics."""

from datetime import datetime

from pydantic import BaseModel, Field


class TopArticleMetricItem(BaseModel):
    """Ranked published article summary with anonymous view and download counts."""

    manuscript_id: int
    title: str
    doi: str | None = None
    published_at: datetime | None = None
    view_count: int = Field(default=0, ge=0)
    download_count: int = Field(default=0, ge=0)
    total_engagement: int = Field(default=0, ge=0)


class JournalAnalyticsResponse(BaseModel):
    """Journal analytics dashboard summary for Chief Editors and System Admins."""

    journal_id: int
    journal_slug: str
    journal_title: str
    total_submissions: int = Field(..., ge=0)
    submissions_by_status: dict[str, int]
    decided_count: int = Field(..., ge=0)
    accepted_count: int = Field(..., ge=0)
    rejected_count: int = Field(..., ge=0)
    acceptance_rate: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Accepted / decided manuscripts ratio in [0.0, 1.0]; 0.0 when no manuscripts are decided.",
    )
    rejection_rate: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Rejected / decided manuscripts ratio in [0.0, 1.0]; 0.0 when no manuscripts are decided.",
    )
    avg_days_to_first_decision: float | None = Field(
        default=None,
        ge=0.0,
        description="Average days from submission to first editorial decision; null when none decided.",
    )
    avg_days_to_publication: float | None = Field(
        default=None,
        ge=0.0,
        description="Average days from submission to publication; null when none published.",
    )
    total_views: int = Field(..., ge=0)
    total_downloads: int = Field(..., ge=0)
    top_articles: list[TopArticleMetricItem] = Field(default_factory=list)
