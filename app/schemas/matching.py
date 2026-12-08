"""Pydantic schemas for AI journal recommendation, editor/reviewer matching, and COI screening."""

from enum import StrEnum

from pydantic import BaseModel, Field, field_validator


class CoiFlag(StrEnum):
    """Deterministic 3-rule Conflict-of-Interest (COI) flags."""

    SELF_AUTHOR_OR_COAUTHOR = "self_author_or_coauthor"
    SHARED_AFFILIATION = "shared_affiliation"
    PRIOR_COAUTHORSHIP = "prior_coauthorship"


class JournalRecommendationRequest(BaseModel):
    """Input payload for recommending matching scholarly journals for a manuscript."""

    title: str = Field(..., min_length=1, max_length=500)
    abstract: str = Field(..., min_length=1, max_length=20000)
    keywords: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("title")
    @classmethod
    def _validate_title(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("title cannot be blank.")
        return stripped

    @field_validator("abstract")
    @classmethod
    def _validate_abstract(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("abstract cannot be blank.")
        return stripped

    @field_validator("keywords")
    @classmethod
    def _clean_keywords(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in value:
            item = raw.strip()
            if not item:
                continue
            key = item.lower()
            if key not in seen:
                seen.add(key)
                cleaned.append(item)
        return cleaned


class JournalRecommendationItem(BaseModel):
    """Ranked journal recommendation with deterministic similarity score and explanation."""

    journal_id: int
    slug: str
    title: str
    similarity_percent: float = Field(..., ge=0.0, le=100.0)
    matched_keywords: list[str] = Field(default_factory=list)
    explanation: str


class CandidateRecommendationItem(BaseModel):
    """Ranked Handling Editor or Reviewer candidate with score breakdown, quotas, reliability, and COI flags."""

    user_id: int
    full_name: str
    email: str
    affiliation: str | None = None
    expertise_keywords: list[str] = Field(default_factory=list)
    is_available: bool
    is_eligible: bool
    active_load: int
    max_active_load: int
    annual_load: int
    annual_quota: int
    quota_remaining: int
    topic_similarity_score: float = Field(..., ge=0.0, le=1.0)
    workload_score: float = Field(..., ge=0.0, le=1.0)
    final_score: float = Field(..., ge=0.0, le=1.0)
    matched_keywords: list[str] = Field(default_factory=list)
    avg_response_days: float | None = None
    completion_rate: float | None = None
    coi_flags: list[CoiFlag] = Field(default_factory=list)
    disqualification_reasons: list[str] = Field(default_factory=list)
    explanation: str
