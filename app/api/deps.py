"""Shared FastAPI dependencies for authentication and per-journal RBAC."""

from collections.abc import Callable

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.adapters.email import DatabaseEmailAdapter, EmailAdapter, SmtpEmailAdapter
from app.adapters.metadata_extractor import (
    DocumentMetadataExtractor,
    LocalDocumentMetadataExtractor,
)
from app.adapters.orcid import OrcidClient, OrcidLookupAdapter
from app.adapters.plagiarism import LocalPlagiarismProvider, PlagiarismProvider
from app.adapters.reference_verification import (
    CrossrefReferenceVerificationClient,
    ReferenceVerificationClient,
)
from app.adapters.storage import LocalFilesystemStorageAdapter, StorageAdapter
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.errors import ForbiddenError, UnauthorizedError
from app.core.security import decode_token
from app.models.journal import JournalRole
from app.models.user import User
from app.services import journal_service

_bearer_scheme = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    """Authenticate a Bearer JWT access token and return the active User."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError(
            "Missing or invalid Authorization header.",
            code="unauthorized",
        )

    user_id = decode_token(
        credentials.credentials,
        expected_type="access",
        settings=settings,
    )
    user = db.get(User, user_id)
    if user is None:
        raise UnauthorizedError(
            "Invalid authentication token.",
            code="invalid_token",
        )

    if not user.is_active:
        raise ForbiddenError(
            "This user account has been deactivated.",
            code="account_deactivated",
        )

    return user


def require_system_admin(current_user: User = Depends(get_current_user)) -> User:
    """Ensure the authenticated user holds System Administrator privileges."""
    if not current_user.is_system_admin:
        raise ForbiddenError(
            "System administrator privileges are required.",
            code="admin_required",
        )
    return current_user


def require_chief_editor_or_admin(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    """Ensure the authenticated user is a System Admin or Chief Editor of at least one active journal."""
    if current_user.is_system_admin:
        return current_user
    if journal_service.is_chief_editor_of_any_active_journal(db, user=current_user):
        return current_user
    raise ForbiddenError(
        "Chief Editor privileges in an active journal or System Administrator privileges are required.",
        code="chief_editor_or_admin_required",
    )


def require_journal_roles(*allowed_roles: JournalRole) -> Callable[..., User]:
    """Dependency factory enforcing per-journal RBAC (System Admins are always permitted)."""

    def _checker(
        journal_id: int,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        journal_service.get_journal_or_404(db, journal_id)
        if not journal_service.has_journal_role(
            db,
            user=current_user,
            journal_id=journal_id,
            allowed_roles=allowed_roles,
        ):
            raise ForbiddenError(
                "You do not hold the required role in this journal.",
                code="journal_role_required",
                details={
                    "journal_id": journal_id,
                    "required_roles": [role.value for role in allowed_roles],
                },
            )
        return current_user

    return _checker


def get_storage_adapter(
    settings: Settings = Depends(get_settings),
) -> StorageAdapter:
    """Return the configured file storage adapter (local filesystem by default)."""
    return LocalFilesystemStorageAdapter(settings.storage_dir)


def get_email_adapter(
    settings: Settings = Depends(get_settings),
) -> EmailAdapter:
    """Return SmtpEmailAdapter when SMTP_HOST is configured, else DatabaseEmailAdapter."""
    if settings.smtp_host and settings.smtp_host.strip():
        return SmtpEmailAdapter(settings=settings)
    return DatabaseEmailAdapter()


def get_plagiarism_provider() -> PlagiarismProvider:
    """Return the configured plagiarism screening provider (pure-Python local engine by default)."""
    return LocalPlagiarismProvider()


def get_metadata_extractor() -> DocumentMetadataExtractor:
    """Return the configured PDF metadata extractor (deterministic local extractor by default)."""
    return LocalDocumentMetadataExtractor()


def get_orcid_client(
    settings: Settings = Depends(get_settings),
) -> OrcidLookupAdapter:
    """Return the configured ORCID lookup adapter (offline-safe by default)."""
    return OrcidClient(
        enabled=settings.orcid_lookup_enabled,
        base_url=settings.orcid_api_base_url,
        timeout_seconds=settings.orcid_timeout_seconds,
    )


def get_reference_verification_client(
    settings: Settings = Depends(get_settings),
) -> ReferenceVerificationClient:
    """Return the configured Crossref reference verification adapter (offline-safe by default)."""
    return CrossrefReferenceVerificationClient(
        enabled=settings.crossref_lookup_enabled,
        base_url=settings.crossref_api_base_url,
        timeout_seconds=settings.crossref_timeout_seconds,
    )
