"""Article Processing Charge (APC) invoicing, simulated payment, waiver, and refund endpoints."""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_journal_roles
from app.core.database import get_db
from app.core.pagination import PaginatedResponse
from app.models.apc import ApcInvoiceStatus
from app.models.journal import JournalRole
from app.models.user import User
from app.schemas.apc import (
    ApcInvoiceCreateRequest,
    ApcInvoiceResponse,
    ApcPaymentRequest,
    ApcReceiptResponse,
    ApcRefundRequest,
    ApcWaiverApproveRequest,
    ApcWaiverRequestCreate,
)
from app.services import apc_service

router = APIRouter(tags=["APC Fees & Invoicing"])


@router.get(
    "/manuscripts/{manuscript_id}/apc-invoice",
    response_model=ApcInvoiceResponse,
    summary="Retrieve a manuscript's APC invoice",
)
def get_manuscript_apc_invoice(
    manuscript_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApcInvoiceResponse:
    """Return the APC invoice tied to a manuscript (submitting author, Chief Editor, or System Admin)."""
    invoice = apc_service.get_invoice_by_manuscript_for_user(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
    )
    return ApcInvoiceResponse.model_validate(invoice)


@router.post(
    "/manuscripts/{manuscript_id}/apc-invoice",
    response_model=ApcInvoiceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Manually issue an APC invoice for an accepted manuscript (Chief Editor or System Admin)",
)
def create_manuscript_apc_invoice(
    manuscript_id: int,
    payload: ApcInvoiceCreateRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApcInvoiceResponse:
    """Create a pending APC invoice for an accepted or in-production manuscript."""
    invoice = apc_service.create_invoice_for_manuscript(
        db,
        manuscript_id=manuscript_id,
        current_user=current_user,
        payload=payload,
    )
    return ApcInvoiceResponse.model_validate(invoice)


@router.get(
    "/journals/{journal_id}/apc-invoices",
    response_model=PaginatedResponse[ApcInvoiceResponse],
    summary="List all APC invoices for a journal (Chief Editor or System Admin)",
)
def list_journal_apc_invoices(
    journal_id: int,
    invoice_status: ApcInvoiceStatus | None = Query(
        default=None,
        alias="status",
        description="Optional filter by invoice status (pending, paid, waived, refunded).",
    ),
    page: int = Query(default=1, ge=1, description="1-based page number."),
    page_size: int = Query(default=20, ge=1, le=100, description="Items per page."),
    _actor: User = Depends(require_journal_roles(JournalRole.CHIEF_EDITOR)),
    db: Session = Depends(get_db),
) -> PaginatedResponse[ApcInvoiceResponse]:
    """List APC invoices for a journal, optionally filtered by lifecycle status."""
    items, total = apc_service.list_journal_invoices_paginated(
        db,
        journal_id=journal_id,
        status_filter=invoice_status,
        page=page,
        page_size=page_size,
    )
    return PaginatedResponse[ApcInvoiceResponse](
        page=page,
        page_size=page_size,
        total=total,
        items=[ApcInvoiceResponse.model_validate(item) for item in items],
    )


@router.get(
    "/apc-invoices/{invoice_id}",
    response_model=ApcInvoiceResponse,
    summary="Retrieve an APC invoice by ID",
)
def get_apc_invoice(
    invoice_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApcInvoiceResponse:
    """Return an APC invoice (submitting author, journal Chief Editor, or System Admin)."""
    invoice = apc_service.get_invoice_for_user(
        db,
        invoice_id=invoice_id,
        current_user=current_user,
    )
    return ApcInvoiceResponse.model_validate(invoice)


@router.post(
    "/apc-invoices/{invoice_id}/pay",
    response_model=ApcInvoiceResponse,
    summary="Submit a simulated APC payment or mark invoice as paid",
)
def pay_apc_invoice(
    invoice_id: int,
    payload: ApcPaymentRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApcInvoiceResponse:
    """Transition a pending APC invoice to paid, recording paid_at and a unique receipt_number."""
    invoice = apc_service.pay_invoice(
        db,
        invoice_id=invoice_id,
        current_user=current_user,
        payload=payload,
    )
    return ApcInvoiceResponse.model_validate(invoice)


@router.get(
    "/apc-invoices/{invoice_id}/receipt",
    response_model=ApcReceiptResponse,
    summary="Retrieve the payment receipt for a paid APC invoice",
)
def get_apc_invoice_receipt(
    invoice_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApcReceiptResponse:
    """Return the simulated payment receipt for a paid (or refunded) APC invoice."""
    return apc_service.get_invoice_receipt(
        db,
        invoice_id=invoice_id,
        current_user=current_user,
    )


@router.post(
    "/apc-invoices/{invoice_id}/waiver-request",
    response_model=ApcInvoiceResponse,
    summary="Submit a fee waiver request (submitting author)",
)
def request_apc_waiver(
    invoice_id: int,
    payload: ApcWaiverRequestCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApcInvoiceResponse:
    """Record a submitting author's written justification requesting an APC fee waiver."""
    invoice = apc_service.request_waiver(
        db,
        invoice_id=invoice_id,
        current_user=current_user,
        payload=payload,
    )
    return ApcInvoiceResponse.model_validate(invoice)


@router.post(
    "/apc-invoices/{invoice_id}/waive",
    response_model=ApcInvoiceResponse,
    summary="Approve an APC fee waiver (Chief Editor or System Admin)",
)
def approve_apc_waiver(
    invoice_id: int,
    payload: ApcWaiverApproveRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApcInvoiceResponse:
    """Approve a waiver on a pending APC invoice (pending -> waived) with an audited waiver_reason."""
    invoice = apc_service.approve_waiver(
        db,
        invoice_id=invoice_id,
        current_user=current_user,
        payload=payload,
    )
    return ApcInvoiceResponse.model_validate(invoice)


@router.post(
    "/apc-invoices/{invoice_id}/refund",
    response_model=ApcInvoiceResponse,
    summary="Issue a simulated APC refund (Chief Editor or System Admin)",
)
def refund_apc_invoice(
    invoice_id: int,
    payload: ApcRefundRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ApcInvoiceResponse:
    """Issue a zero-cost simulated refund on a paid APC invoice (paid -> refunded)."""
    invoice = apc_service.refund_invoice(
        db,
        invoice_id=invoice_id,
        current_user=current_user,
        payload=payload,
    )
    return ApcInvoiceResponse.model_validate(invoice)
