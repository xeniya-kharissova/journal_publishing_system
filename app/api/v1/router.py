"""API v1 router aggregation."""

from fastapi import APIRouter

from app.api.v1 import (
    admin_automation,
    admin_email_logs,
    admin_journals,
    admin_users,
    apc,
    auth,
    decisions,
    editor_invitations,
    indexing,
    journals,
    manuscripts,
    notifications,
    orcid,
    plagiarism,
    public,
    publishing,
    reference_validation,
    reviews,
    users,
)

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(admin_users.router)
api_router.include_router(admin_journals.router)
api_router.include_router(admin_email_logs.router)
api_router.include_router(admin_automation.router)
api_router.include_router(journals.router)
api_router.include_router(publishing.router)
api_router.include_router(public.router)
api_router.include_router(indexing.router)
api_router.include_router(manuscripts.router)
api_router.include_router(plagiarism.router)
api_router.include_router(reference_validation.router)
api_router.include_router(editor_invitations.router)
api_router.include_router(reviews.router)
api_router.include_router(decisions.router)
api_router.include_router(apc.router)
api_router.include_router(notifications.router)
api_router.include_router(orcid.router)
