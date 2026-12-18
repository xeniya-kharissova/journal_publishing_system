"""Pydantic schemas for Article Processing Charge (APC) invoicing, payment, and waivers."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.apc import ApcInvoiceStatus


def _clean_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _require_non_blank(value: str, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} cannot be blank.")
    return stripped


class ApcInvoiceCreateRequest(BaseModel):
    """Optional overrides when a Chief Editor or System Admin manually issues an APC invoice."""

    amount_cents: int | None = Field(default=None, ge=0, le=100_000_000)
    currency: str | None = Field(default=None, min_length=3, max_length=3)

    @field_validator("currency")
    @classmethod
    def _validate_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().upper()
        if len(cleaned) != 3 or not cleaned.isalpha():
            raise ValueError("currency must be a 3-letter ISO currency code (e.g., USD, EUR).")
        return cleaned


class ApcPaymentRequest(BaseModel):
    """Optional payload for submitting a simulated APC payment or marking an invoice paid."""

    note: str | None = Field(default=None, max_length=2000)

    @field_validator("note")
    @classmethod
    def _clean_note(cls, value: str | None) -> str | None:
        return _clean_optional_str(value)


class ApcWaiverRequestCreate(BaseModel):
    """Author-submitted fee waiver request with written justification."""

    reason: str = Field(..., min_length=1, max_length=4000)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        return _require_non_blank(value, "reason")


class ApcWaiverApproveRequest(BaseModel):
    """Chief Editor / System Admin waiver approval payload."""

    waiver_reason: str = Field(..., min_length=1, max_length=4000)

    @field_validator("waiver_reason")
    @classmethod
    def _validate_waiver_reason(cls, value: str) -> str:
        return _require_non_blank(value, "waiver_reason")


class ApcRefundRequest(BaseModel):
    """Chief Editor / System Admin simulated refund payload."""

    refund_reason: str | None = Field(default=None, max_length=4000)

    @field_validator("refund_reason")
    @classmethod
    def _clean_refund_reason(cls, value: str | None) -> str | None:
        return _clean_optional_str(value)


class ApcInvoiceResponse(BaseModel):
    """Serialized APC invoice record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    invoice_number: str
    manuscript_id: int
    journal_id: int
    payer_user_id: int
    amount_cents: int
    currency: str
    status: ApcInvoiceStatus
    waiver_requested: bool
    waiver_request_reason: str | None
    waiver_requested_at: datetime | None
    waiver_reason: str | None
    waived_by_id: int | None
    waived_at: datetime | None
    paid_at: datetime | None
    paid_by_id: int | None
    receipt_number: str | None
    refund_reason: str | None
    refunded_by_id: int | None
    refunded_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ApcReceiptResponse(BaseModel):
    """Zero-cost simulated payment receipt returned for a paid (or refunded) APC invoice."""

    invoice_id: int
    invoice_number: str
    receipt_number: str
    manuscript_id: int
    manuscript_title: str
    journal_id: int
    journal_title: str
    payer_user_id: int
    payer_name: str
    payer_email: str
    amount_cents: int
    currency: str
    status: ApcInvoiceStatus
    paid_at: datetime
    refunded_at: datetime | None = None
