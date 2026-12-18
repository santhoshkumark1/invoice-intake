"""Schemas.

ExtractedInvoice is what Claude returns (structured outputs). Amounts are floats and dates are
ISO strings there because that is what a JSON schema expresses cleanly; `normalize()` turns them
into Decimal and date before any rule runs, so no money arithmetic ever happens on floats.
"""
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal, Optional

from pydantic import BaseModel, Field

CENT = Decimal("0.01")


class ExtractedLine(BaseModel):
    description: str
    quantity: float
    unit_price: float
    amount: float


class ExtractedInvoice(BaseModel):
    vendor_name: str = Field(description="Vendor name exactly as printed on the invoice")
    invoice_number: str
    invoice_date: str = Field(description="ISO 8601 date, YYYY-MM-DD")
    due_date: Optional[str] = Field(description="ISO 8601 date, YYYY-MM-DD, or null if absent")
    currency: str = Field(description="ISO 4217 code, e.g. USD")
    po_number: Optional[str] = Field(description="Purchase order number, or null if none is printed")
    line_items: list[ExtractedLine]
    subtotal: float
    tax: float
    total: float
    unreadable_fields: list[str] = Field(
        description="Names of fields that were missing or illegible; never guess a value for these")


def money(value: float | str | Decimal) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


class Line(BaseModel):
    description: str
    quantity: Decimal
    unit_price: Decimal
    amount: Decimal


class Invoice(BaseModel):
    vendor_name: str
    invoice_number: str
    invoice_date: Optional[date]
    due_date: Optional[date]
    currency: str
    po_number: Optional[str]
    line_items: list[Line]
    subtotal: Decimal
    tax: Decimal
    total: Decimal
    unreadable_fields: list[str] = []


def _parse_date(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None   # validation flags it; we never guess a date


def normalize(x: ExtractedInvoice) -> Invoice:
    po = (x.po_number or "").strip() or None
    return Invoice(
        vendor_name=x.vendor_name.strip(),
        invoice_number=x.invoice_number.strip(),
        invoice_date=_parse_date(x.invoice_date),
        due_date=_parse_date(x.due_date),
        currency=x.currency.strip().upper(),
        po_number=po,
        line_items=[Line(description=l.description, quantity=Decimal(str(l.quantity)),
                         unit_price=money(l.unit_price), amount=money(l.amount)) for l in x.line_items],
        subtotal=money(x.subtotal), tax=money(x.tax), total=money(x.total),
        unreadable_fields=list(x.unreadable_fields),
    )


class Issue(BaseModel):
    code: str
    field: Optional[str]
    message: str
    severity: Literal["block", "review"]


Status = Literal["ready_for_approval", "needs_review", "approved", "rejected"]
