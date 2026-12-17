"""SQLAlchemy ORM models registry."""

from app.core.database import Base
from app.models.analytics import ArticleMetricEvent, ArticleMetricEventType
from app.models.apc import ApcInvoice, ApcInvoiceStatus
from app.models.decision import EditorialDecision, EditorialDecisionType
from app.models.editor_invitation import EditorInvitation, EditorInvitationStatus
from app.models.email_verification import EmailVerificationToken
from app.models.journal import (
    AnonymityMode,
    Journal,
    JournalMembership,
    JournalRole,
    JournalWorkflowConfig,
)
from app.models.manuscript import (
    Manuscript,
    ManuscriptAuthor,
    ManuscriptStatus,
    ManuscriptStatusHistory,
    ManuscriptVersion,
)
from app.models.notification import (
    EmailLog,
    EmailLogStatus,
    EmailProvider,
    JournalEmailTemplate,
    Notification,
    NotificationEventType,
)
from app.models.password_reset import PasswordResetToken
from app.models.plagiarism import (
    PlagiarismReport,
    PlagiarismSourceScope,
    PlagiarismStatus,
)
from app.models.publishing import Issue, IssueStatus, Volume
from app.models.reference_validation import (
    ReferenceValidationReport,
    ReferenceValidationStatus,
)
from app.models.review import (
    Review,
    ReviewInvitation,
    ReviewInvitationStatus,
    ReviewRecommendation,
)
from app.models.revoked_token import RevokedToken
from app.models.technical_check import TechnicalCheckReport, TechnicalCheckStatus
from app.models.user import User

__all__ = [
    "AnonymityMode",
    "ApcInvoice",
    "ApcInvoiceStatus",
    "ArticleMetricEvent",
    "ArticleMetricEventType",
    "Base",
    "EditorialDecision",
    "EditorialDecisionType",
    "EditorInvitation",
    "EditorInvitationStatus",
    "EmailLog",
    "EmailLogStatus",
    "EmailProvider",
    "EmailVerificationToken",
    "Issue",
    "IssueStatus",
    "Journal",
    "JournalEmailTemplate",
    "JournalMembership",
    "JournalRole",
    "JournalWorkflowConfig",
    "Manuscript",
    "ManuscriptAuthor",
    "ManuscriptStatus",
    "ManuscriptStatusHistory",
    "ManuscriptVersion",
    "Notification",
    "NotificationEventType",
    "PasswordResetToken",
    "PlagiarismReport",
    "PlagiarismSourceScope",
    "PlagiarismStatus",
    "ReferenceValidationReport",
    "ReferenceValidationStatus",
    "Review",
    "ReviewInvitation",
    "ReviewInvitationStatus",
    "ReviewRecommendation",
    "RevokedToken",
    "TechnicalCheckReport",
    "TechnicalCheckStatus",
    "User",
    "Volume",
]
