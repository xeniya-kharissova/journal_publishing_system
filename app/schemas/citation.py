"""Pydantic schemas and enums for Citation Export and Metadata Indexing Feed endpoints."""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel


class CitationFormat(StrEnum):
    """Supported scholarly citation export formats."""

    BIBTEX = "bibtex"
    RIS = "ris"
    CSL_JSON = "csl-json"


class IndexingAuthorRecord(BaseModel):
    """Structured author entry within an OAI-PMH / Crossref-style indexing record."""

    author_order: int
    full_name: str
    given: str | None
    family: str
    affiliation: str | None
    orcid: str | None
    is_corresponding: bool


class IndexingJournalMetadata(BaseModel):
    """Container journal metadata embedded in an indexing record."""

    id: int
    slug: str
    title: str
    issn: str | None
    publisher_name: str | None
    doi_prefix: str


class IndexingArticleUrls(BaseModel):
    """Canonical public resource and citation export URLs for an indexed article."""

    detail: str
    html: str
    pdf: str
    bibtex: str
    ris: str
    csl_json: str


class IndexingArticleRecord(BaseModel):
    """OAI-PMH / Crossref-style JSON metadata record for a published scholarly article."""

    oai_identifier: str
    datestamp: datetime | None
    set_spec: str
    article_id: int
    type: str = "journal-article"
    doi: str | None
    title: str
    abstract: str
    keywords: list[str]
    subject_area: str | None
    authors: list[IndexingAuthorRecord]
    journal: IndexingJournalMetadata
    volume: int | None
    issue: int | None
    page_range: str | None
    publication_year: int | None
    published_at: datetime | None
    urls: IndexingArticleUrls
