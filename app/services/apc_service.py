"""Business logic for optional Article Processing Charge (APC) invoicing, payment, and waivers."""

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.models.apc import ApcInvoice, ApcInvoiceStatus
from app.models.journal import Journal
from app.models.manuscript import Manuscript, ManuscriptStatus
from app.models.user import User
from app.schemas.apc import (
    ApcInvoiceCreateRequest,
    ApcPaymentRequest,
    ApcReceiptResponse,
    ApcRefundRequest,
    ApcWaiverApproveRequest,
    ApcWaiverRequestCreate,
)
from app.services import journal_service, manuscript_service

_ELIGIBLE_MANUAL_INVOICE_STATUSES = {
    ManuscriptStatus.ACCEPTED.value,
    ManuscriptStatus.PRODUCTION.value,
}

_SATISFIED_APC_STATUSES = {
    ApcInvoiceStatus.PAID.value,
    ApcInvoiceStatus.WAIVED.value,
}

_TERMINAL_CANCELED_MANUSCRIPT_STATUSES = {
    ManuscriptStatus.WITHDRAWN.value,
    ManuscriptStatus.REJECTED.value,
}


def _require_non_terminal_manuscript(invoice: ApcInvoice) -> None:
    """Reject APC payment/waiver mutations when the parent manuscript is withdrawn or rejected."""
    manuscript_status = invoice.manuscript.status
    if manuscript_status in _TERMINAL_CANCELED_MANUSCRIPT_STATUSES:
        raise ConflictError(
            f"Cannot modify APC invoice while manuscript is in terminal '{manuscript_status}' status.",
            code="manuscript_terminal_status",
            details={
                "invoice_id": invoice.id,
                "manuscript_id": invoice.manuscript_id,
                "manuscript_status": manuscript_status,
            },
        )


def generate_invoice_number(
    *,
    journal_id: int,
    manuscript_id: int,
    issued_at: datetime | None = None,
) -> str:
    """Build a deterministic, unique, human-readable APC invoice identifier."""
    year = (issued_at or datetime.now(UTC)).year
    return f"INV-{year}-{journal_id:03d}-{manuscript_id:05d}"


def generate_receipt_number(
    *,
    invoice_id: int,
    manuscript_id: int,
    paid_at: datetime | None = None,
) -> str:
    """Build a deterministic, unique payment receipt identifier."""
    year = (paid_at or datetime.now(UTC)).year
    return f"RCPT-{year}-{invoice_id:06d}-{manuscript_id:05d}"


def get_invoice_or_404(db: Session, invoice_id: int) -> ApcInvoice:
    """Return an ApcInvoice with manuscript, journal, and payer loaded, or raise 404."""
    invoice = db.scalar(
        select(ApcInvoice)
        .options(
            selectinload(ApcInvoice.manuscript).selectinload(Manuscript.co_authors),
            selectinload(ApcInvoice.journal),
            selectinload(ApcInvoice.payer),
        )
        .where(ApcInvoice.id == invoice_id)
    )
    if invoice is None:
        raise NotFoundError(
            f"APC invoice {invoice_id} was not found.",
            code="apc_invoice_not_found",
            details={"invoice_id": invoice_id},
        )
    return invoice


def get_invoice_for_manuscript(db: Session, *, manuscript_id: int) -> ApcInvoice | None:
    """Return the ApcInvoice for a manuscript if one exists, otherwise None."""
    return db.scalar(
        select(ApcInvoice)
        .options(
            selectinload(ApcInvoice.manuscript).selectinload(Manuscript.co_authors),
            selectinload(ApcInvoice.journal),
            selectinload(ApcInvoice.payer),
        )
        .where(ApcInvoice.manuscript_id == manuscript_id)
    )


def ensure_invoice_for_accepted_manuscript(
    db: Session,
    *,
    manuscript: Manuscript,
    journal: Journal,
    commit: bool = False,
) -> ApcInvoice | None:
    """Create a pending APC invoice when a manuscript is accepted in an APC-enabled journal."""
    if not journal.apc_enabled:
        return None

    existing = get_invoice_for_manuscript(db, manuscript_id=manuscript.id)
    if existing is not None:
        return existing

    now = datetime.now(UTC)
    invoice = ApcInvoice(
        invoice_number=generate_invoice_number(
            journal_id=journal.id,
            manuscript_id=manuscript.id,
            issued_at=now,
        ),
        manuscript_id=manuscript.id,
        journal_id=journal.id,
        payer_user_id=manuscript.submitter_id,
        amount_cents=journal.apc_amount_cents,
        currency=journal.apc_currency,
        status=ApcInvoiceStatus.PENDING.value,
    )
    db.add(invoice)
    if commit:
        db.commit()
        db.refresh(invoice)
    return invoice


def create_invoice_for_manuscript(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
    payload: ApcInvoiceCreateRequest | None = None,
) -> ApcInvoice:
    """Manually issue an APC invoice for an accepted/in-production manuscript (Chief Editor or Admin)."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    if not manuscript_service.has_chief_editorial_access(
        db,
        manuscript=manuscript,
        user=current_user,
    ):
        raise ForbiddenError(
            "Only a non-conflicted journal Chief Editor or System Admin can issue APC invoices.",
            code="apc_chief_editor_required",
            details={"journal_id": manuscript.journal_id, "manuscript_id": manuscript.id},
        )

    if manuscript.status not in _ELIGIBLE_MANUAL_INVOICE_STATUSES:
        raise ConflictError(
            f"APC invoices can only be issued for manuscripts in 'accepted' or 'production' status "
            f"(current: '{manuscript.status}').",
            code="manuscript_not_eligible_for_invoice",
            details={"manuscript_id": manuscript.id, "status": manuscript.status},
        )

    existing = get_invoice_for_manuscript(db, manuscript_id=manuscript.id)
    if existing is not None:
        raise ConflictError(
            f"An APC invoice already exists for manuscript {manuscript.id}.",
            code="apc_invoice_already_exists",
            details={"manuscript_id": manuscript.id, "invoice_id": existing.id},
        )

    journal = journal_service.get_journal_or_404(db, manuscript.journal_id)
    amount_cents = (
        payload.amount_cents
        if payload is not None and payload.amount_cents is not None
        else journal.apc_amount_cents
    )
    currency = (
        payload.currency
        if payload is not None and payload.currency is not None
        else journal.apc_currency
    )

    now = datetime.now(UTC)
    invoice = ApcInvoice(
        invoice_number=generate_invoice_number(
            journal_id=journal.id,
            manuscript_id=manuscript.id,
            issued_at=now,
        ),
        manuscript_id=manuscript.id,
        journal_id=journal.id,
        payer_user_id=manuscript.submitter_id,
        amount_cents=amount_cents,
        currency=currency,
        status=ApcInvoiceStatus.PENDING.value,
    )
    db.add(invoice)
    db.commit()
    db.refresh(invoice)
    return invoice


def _can_view_or_pay_invoice(
    db: Session,
    *,
    invoice: ApcInvoice,
    user: User,
) -> bool:
    """Return True if user is the submitting author (payer) or a non-conflicted Chief Editor / Admin."""
    if invoice.payer_user_id == user.id:
        return True
    return manuscript_service.has_chief_editorial_access(
        db,
        manuscript=invoice.manuscript,
        user=user,
    )


def get_invoice_by_manuscript_for_user(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
) -> ApcInvoice:
    """Return a manuscript's APC invoice for its submitting author, Chief Editor, or System Admin."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    is_allowed = manuscript.submitter_id == current_user.id or (
        manuscript_service.has_chief_editorial_access(
            db,
            manuscript=manuscript,
            user=current_user,
        )
    )
    if not is_allowed:
        raise ForbiddenError(
            "You do not have permission to view the APC invoice for this manuscript.",
            code="apc_invoice_access_forbidden",
            details={"manuscript_id": manuscript.id},
        )

    invoice = get_invoice_for_manuscript(db, manuscript_id=manuscript.id)
    if invoice is None:
        raise NotFoundError(
            f"No APC invoice was found for manuscript {manuscript.id}.",
            code="apc_invoice_not_found",
            details={"manuscript_id": manuscript.id},
        )
    return invoice


def get_invoice_for_user(
    db: Session,
    *,
    invoice_id: int,
    current_user: User,
) -> ApcInvoice:
    """Return an APC invoice by ID for its payer, journal Chief Editor, or System Admin."""
    invoice = get_invoice_or_404(db, invoice_id)
    if not _can_view_or_pay_invoice(db, invoice=invoice, user=current_user):
        raise ForbiddenError(
            "You do not have permission to view this APC invoice.",
            code="apc_invoice_access_forbidden",
            details={"invoice_id": invoice.id},
        )
    return invoice


def list_journal_invoices_paginated(
    db: Session,
    *,
    journal_id: int,
    status_filter: ApcInvoiceStatus | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[ApcInvoice], int]:
    """List APC invoices for a journal, optionally filtered by status."""
    journal_service.get_journal_or_404(db, journal_id)
    query = select(ApcInvoice).where(ApcInvoice.journal_id == journal_id)
    if status_filter is not None:
        query = query.where(ApcInvoice.status == status_filter.value)

    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = list(
        db.scalars(
            query.order_by(ApcInvoice.created_at.desc(), ApcInvoice.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    return items, int(total)


def pay_invoice(
    db: Session,
    *,
    invoice_id: int,
    current_user: User,
    payload: ApcPaymentRequest | None = None,
) -> ApcInvoice:
    """Submit a simulated payment or mark an invoice as paid (pending -> paid)."""
    _ = payload  # Reserved for future optional metadata; zero external payment gateway calls.
    invoice = get_invoice_or_404(db, invoice_id)
    if not _can_view_or_pay_invoice(db, invoice=invoice, user=current_user):
        raise ForbiddenError(
            "Only the submitting author, a non-conflicted Chief Editor, or a System Admin can pay this invoice.",
            code="apc_payment_forbidden",
            details={"invoice_id": invoice.id},
        )

    _require_non_terminal_manuscript(invoice)

    if invoice.status != ApcInvoiceStatus.PENDING.value:
        raise ConflictError(
            f"Cannot pay an APC invoice in '{invoice.status}' status; only 'pending' invoices can be paid.",
            code="invalid_invoice_transition",
            details={
                "invoice_id": invoice.id,
                "current_status": invoice.status,
                "target_status": ApcInvoiceStatus.PAID.value,
            },
        )

    now = datetime.now(UTC)
    invoice.status = ApcInvoiceStatus.PAID.value
    invoice.paid_at = now
    invoice.paid_by_id = current_user.id
    invoice.receipt_number = generate_receipt_number(
        invoice_id=invoice.id,
        manuscript_id=invoice.manuscript_id,
        paid_at=now,
    )
    db.add(invoice)
    db.commit()
    db.refresh(invoice)
    return invoice


def get_invoice_receipt(
    db: Session,
    *,
    invoice_id: int,
    current_user: User,
) -> ApcReceiptResponse:
    """Return the payment receipt for a paid (or refunded) APC invoice."""
    invoice = get_invoice_for_user(db, invoice_id=invoice_id, current_user=current_user)
    if invoice.receipt_number is None or invoice.paid_at is None:
        raise ConflictError(
            f"No payment receipt is available for an invoice in '{invoice.status}' status.",
            code="apc_receipt_unavailable",
            details={"invoice_id": invoice.id, "status": invoice.status},
        )

    return ApcReceiptResponse(
        invoice_id=invoice.id,
        invoice_number=invoice.invoice_number,
        receipt_number=invoice.receipt_number,
        manuscript_id=invoice.manuscript_id,
        manuscript_title=invoice.manuscript.title,
        journal_id=invoice.journal_id,
        journal_title=invoice.journal.title,
        payer_user_id=invoice.payer_user_id,
        payer_name=invoice.payer.full_name,
        payer_email=invoice.payer.email,
        amount_cents=invoice.amount_cents,
        currency=invoice.currency,
        status=ApcInvoiceStatus(invoice.status),
        paid_at=invoice.paid_at,
        refunded_at=invoice.refunded_at,
    )


def request_waiver(
    db: Session,
    *,
    invoice_id: int,
    current_user: User,
    payload: ApcWaiverRequestCreate,
) -> ApcInvoice:
    """Record an author's written fee waiver request on a pending APC invoice."""
    invoice = get_invoice_or_404(db, invoice_id)
    if invoice.payer_user_id != current_user.id:
        raise ForbiddenError(
            "Only the submitting author can submit a fee waiver request for this invoice.",
            code="apc_waiver_request_forbidden",
            details={"invoice_id": invoice.id},
        )

    _require_non_terminal_manuscript(invoice)

    if invoice.status != ApcInvoiceStatus.PENDING.value:
        raise ConflictError(
            f"Fee waiver requests can only be submitted for 'pending' invoices (current: '{invoice.status}').",
            code="invalid_invoice_transition",
            details={
                "invoice_id": invoice.id,
                "current_status": invoice.status,
                "target_status": "waiver_requested",
            },
        )

    invoice.waiver_requested = True
    invoice.waiver_request_reason = payload.reason
    invoice.waiver_requested_at = datetime.now(UTC)
    db.add(invoice)
    db.commit()
    db.refresh(invoice)
    return invoice


def approve_waiver(
    db: Session,
    *,
    invoice_id: int,
    current_user: User,
    payload: ApcWaiverApproveRequest,
) -> ApcInvoice:
    """Approve an APC fee waiver (pending -> waived) as non-conflicted Chief Editor or System Admin."""
    invoice = get_invoice_or_404(db, invoice_id)
    if not manuscript_service.has_chief_editorial_access(
        db,
        manuscript=invoice.manuscript,
        user=current_user,
    ):
        raise ForbiddenError(
            "Only a non-conflicted journal Chief Editor or System Admin can approve APC waivers.",
            code="apc_chief_editor_required",
            details={"invoice_id": invoice.id, "journal_id": invoice.journal_id},
        )

    _require_non_terminal_manuscript(invoice)

    if invoice.status != ApcInvoiceStatus.PENDING.value:
        raise ConflictError(
            f"Cannot waive an APC invoice in '{invoice.status}' status; only 'pending' invoices can be waived.",
            code="invalid_invoice_transition",
            details={
                "invoice_id": invoice.id,
                "current_status": invoice.status,
                "target_status": ApcInvoiceStatus.WAIVED.value,
            },
        )

    invoice.status = ApcInvoiceStatus.WAIVED.value
    invoice.waiver_reason = payload.waiver_reason
    invoice.waived_by_id = current_user.id
    invoice.waived_at = datetime.now(UTC)
    db.add(invoice)
    db.commit()
    db.refresh(invoice)
    return invoice


def refund_invoice(
    db: Session,
    *,
    invoice_id: int,
    current_user: User,
    payload: ApcRefundRequest | None = None,
) -> ApcInvoice:
    """Issue a simulated refund (paid -> refunded) as non-conflicted Chief Editor or System Admin."""
    invoice = get_invoice_or_404(db, invoice_id)
    if not manuscript_service.has_chief_editorial_access(
        db,
        manuscript=invoice.manuscript,
        user=current_user,
    ):
        raise ForbiddenError(
            "Only a non-conflicted journal Chief Editor or System Admin can issue APC refunds.",
            code="apc_chief_editor_required",
            details={"invoice_id": invoice.id, "journal_id": invoice.journal_id},
        )

    if invoice.status != ApcInvoiceStatus.PAID.value:
        raise ConflictError(
            f"Cannot refund an APC invoice in '{invoice.status}' status; only 'paid' invoices can be refunded.",
            code="invalid_invoice_transition",
            details={
                "invoice_id": invoice.id,
                "current_status": invoice.status,
                "target_status": ApcInvoiceStatus.REFUNDED.value,
            },
        )

    invoice.status = ApcInvoiceStatus.REFUNDED.value
    invoice.refund_reason = payload.refund_reason if payload is not None else None
    invoice.refunded_by_id = current_user.id
    invoice.refunded_at = datetime.now(UTC)
    db.add(invoice)
    db.commit()
    db.refresh(invoice)
    return invoice


def is_apc_publication_gate_satisfied(
    db: Session,
    *,
    manuscript: Manuscript,
    journal: Journal,
) -> tuple[bool, ApcInvoice | None]:
    """Check whether a manuscript satisfies the APC publication quality gate."""
    if not journal.apc_enabled:
        return True, None

    invoice = get_invoice_for_manuscript(db, manuscript_id=manuscript.id)
    if invoice is None:
        return False, None
    return invoice.status in _SATISFIED_APC_STATUSES, invoice
