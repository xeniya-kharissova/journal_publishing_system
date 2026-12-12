"""Unauthenticated Open-Access Public Reader, Auto-Generated HTML, PDF & Article Search endpoints."""

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.adapters.storage import StorageAdapter
from app.api.deps import get_storage_adapter
from app.core.database import get_db
from app.core.pagination import PaginatedResponse
from app.schemas.publishing import (
    PublicArticleDetailResponse,
    PublicArticleSummaryResponse,
    PublicIssueDetailResponse,
    PublicVolumeResponse,
)
from app.services import publishing_service

router = APIRouter(prefix="/public", tags=["Public Reader & Open Access"])


@router.get(
    "/journals/{journal_slug}/volumes",
    response_model=list[PublicVolumeResponse],
    summary="Browse published volumes and published issues for an active journal (public)",
)
def list_public_journal_volumes(
    journal_slug: str,
    db: Session = Depends(get_db),
) -> list[PublicVolumeResponse]:
    """Return published volumes (with nested published issues only) for any active journal."""
    return publishing_service.list_public_volumes_for_journal(
        db,
        journal_slug=journal_slug,
    )


@router.get(
    "/journals/{journal_slug}/issues/{issue_id}",
    response_model=PublicIssueDetailResponse,
    summary="View a published issue's table of contents (public)",
)
def get_public_issue_toc(
    journal_slug: str,
    issue_id: int,
    db: Session = Depends(get_db),
) -> PublicIssueDetailResponse:
    """Return a published issue and its published articles; draft issues return 404."""
    return publishing_service.get_public_issue_toc(
        db,
        journal_slug=journal_slug,
        issue_id=issue_id,
    )


@router.get(
    "/articles",
    response_model=PaginatedResponse[PublicArticleSummaryResponse],
    summary="Search published open-access articles (public)",
)
def search_public_articles(
    q: str | None = Query(
        default=None,
        description="Optional case-insensitive search across title, abstract, keywords, or DOI.",
    ),
    journal_slug: str | None = Query(
        default=None,
        description="Optional filter by active journal slug.",
    ),
    year: int | None = Query(
        default=None,
        ge=1900,
        le=2200,
        description="Optional filter by publication year.",
    ),
    page: int = Query(default=1, ge=1, description="1-based page number."),
    page_size: int = Query(default=20, ge=1, le=100, description="Items per page."),
    db: Session = Depends(get_db),
) -> PaginatedResponse[PublicArticleSummaryResponse]:
    """Return paginated published articles matching optional search and filter criteria."""
    items, total = publishing_service.search_public_articles_paginated(
        db,
        q=q,
        journal_slug=journal_slug,
        year=year,
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse[PublicArticleSummaryResponse](
        page=page,
        page_size=page_size,
        total=total,
        items=items,
    )


@router.get(
    "/articles/{manuscript_id}",
    response_model=PublicArticleDetailResponse,
    summary="View full bibliographic metadata of a published article (public)",
)
def get_public_article_detail(
    manuscript_id: int,
    db: Session = Depends(get_db),
) -> PublicArticleDetailResponse:
    """Return full published article metadata; unpublished manuscripts return 404."""
    return publishing_service.get_public_article_detail(db, manuscript_id=manuscript_id)


@router.get(
    "/articles/{manuscript_id}/html",
    response_class=HTMLResponse,
    summary="Read auto-generated server-rendered HTML view of a published article (public)",
    responses={
        200: {
            "content": {"text/html": {}},
            "description": "Server-rendered HTML5 view assembled from metadata and extracted PDF text.",
        }
    },
)
def get_public_article_html(
    manuscript_id: int,
    db: Session = Depends(get_db),
) -> HTMLResponse:
    """Render a clean HTML5 view of a published article; unpublished manuscripts return 404."""
    html_content = publishing_service.render_public_article_html(db, manuscript_id=manuscript_id)
    return HTMLResponse(content=html_content)


@router.get(
    "/articles/{manuscript_id}/pdf",
    summary="Download the published PDF of an open-access article (public)",
    responses={
        200: {
            "content": {"application/pdf": {}},
            "description": "Raw PDF bytes of the latest published version.",
        }
    },
)
def download_public_article_pdf(
    manuscript_id: int,
    db: Session = Depends(get_db),
    storage: StorageAdapter = Depends(get_storage_adapter),
) -> Response:
    """Stream the published PDF to unauthenticated readers; unpublished manuscripts return 404."""
    pdf_bytes, filename = publishing_service.download_public_article_pdf(
        db,
        manuscript_id=manuscript_id,
        storage=storage,
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
