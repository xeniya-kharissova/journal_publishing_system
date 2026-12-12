"""Public OAI-PMH / Crossref-style metadata indexing feed endpoints."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.pagination import PaginatedResponse
from app.schemas.citation import IndexingArticleRecord
from app.services import citation_service

router = APIRouter(prefix="/indexing", tags=["Metadata Indexing & Harvesting"])


@router.get(
    "/articles",
    response_model=PaginatedResponse[IndexingArticleRecord],
    summary="Harvest published article metadata in OAI-PMH / Crossref-style JSON (public)",
)
def list_indexing_articles(
    journal_slug: str | None = Query(
        default=None,
        description="Optional filter by active journal slug (OAI setSpec).",
    ),
    from_date: str | None = Query(
        default=None,
        description="Inclusive lower bound on publication date/timestamp (ISO 8601 YYYY-MM-DD or datetime).",
    ),
    until_date: str | None = Query(
        default=None,
        description="Inclusive upper bound on publication date/timestamp (ISO 8601 YYYY-MM-DD or datetime).",
    ),
    page: int = Query(default=1, ge=1, description="1-based page number."),
    page_size: int = Query(default=20, ge=1, le=100, description="Items per page."),
    db: Session = Depends(get_db),
) -> PaginatedResponse[IndexingArticleRecord]:
    """Return structured metadata records for published articles only, omitting unpublished manuscripts."""
    items, total = citation_service.list_indexing_articles_paginated(
        db,
        journal_slug=journal_slug,
        from_date=from_date,
        until_date=until_date,
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse[IndexingArticleRecord](
        page=page,
        page_size=page_size,
        total=total,
        items=items,
    )
