"""Current-user profile, active journal role, and user search endpoints."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_chief_editor_or_admin
from app.core.database import get_db
from app.core.pagination import PaginatedResponse
from app.models.user import User
from app.schemas.analytics import ReviewerStatsResponse
from app.schemas.user import (
    UserJournalRoleResponse,
    UserProfileResponse,
    UserProfileUpdateRequest,
    UserSearchItemResponse,
)
from app.services import analytics_service, journal_service, user_service

router = APIRouter(prefix="/users", tags=["User Profiles"])


@router.get(
    "/me",
    response_model=UserProfileResponse,
    summary="Get the authenticated user's profile",
)
def get_my_profile(current_user: User = Depends(get_current_user)) -> UserProfileResponse:
    """Return profile details for the currently authenticated user."""
    return UserProfileResponse.model_validate(current_user)


@router.patch(
    "/me",
    response_model=UserProfileResponse,
    summary="Update the authenticated user's profile",
)
def update_my_profile(
    payload: UserProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserProfileResponse:
    """Partially update profile fields for the currently authenticated user."""
    updated = user_service.update_own_profile(db, current_user, payload)
    return UserProfileResponse.model_validate(updated)


@router.get(
    "/me/journal-roles",
    response_model=list[UserJournalRoleResponse],
    summary="List the authenticated user's roles across active journals",
)
def get_my_journal_roles(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[UserJournalRoleResponse]:
    """Return actual active-journal role memberships for the authenticated user."""
    return journal_service.list_user_active_journal_roles(db, user_id=current_user.id)


@router.get(
    "/me/reviewer-stats",
    response_model=ReviewerStatsResponse,
    summary="Get the authenticated user's reviewer engagement statistics",
)
def get_my_reviewer_stats(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ReviewerStatsResponse:
    """Return review engagement, workload, and turnaround metrics across all journals."""
    return analytics_service.get_my_reviewer_stats(db, current_user=current_user)


@router.get(
    "/search",
    response_model=PaginatedResponse[UserSearchItemResponse],
    summary="Search active users by name, email, or affiliation (Chief Editor or System Admin)",
)
def search_users(
    q: str = Query(
        ...,
        description="Case-insensitive substring matched against full_name, email, and affiliation (min 2 non-whitespace chars).",
    ),
    page: int = Query(default=1, ge=1, description="1-based page number."),
    page_size: int = Query(default=20, ge=1, le=100, description="Items per page."),
    _actor: User = Depends(require_chief_editor_or_admin),
    db: Session = Depends(get_db),
) -> PaginatedResponse[UserSearchItemResponse]:
    """Search active platform users to support role assignment without raw user IDs."""
    items, total = user_service.search_active_users_paginated(
        db,
        query_text=q,
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse[UserSearchItemResponse](
        page=page,
        page_size=page_size,
        total=total,
        items=[UserSearchItemResponse.model_validate(u) for u in items],
    )
