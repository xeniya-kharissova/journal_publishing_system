"""Pydantic schemas for ORCID validation and public researcher metadata lookup."""

from pydantic import BaseModel, ConfigDict, Field


class OrcidLookupResponse(BaseModel):
    """Normalized researcher metadata returned by GET /api/v1/orcid/{orcid}."""

    model_config = ConfigDict(from_attributes=True)

    orcid: str
    profile_url: str
    verified_online: bool
    name: str | None = None
    given_name: str | None = None
    family_name: str | None = None
    credit_name: str | None = None
    affiliation: str | None = None
    affiliations: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
