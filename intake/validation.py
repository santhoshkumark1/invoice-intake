"""Deterministic checks that decide whether an extracted invoice is ready for a person to approve.

The language model is never trusted to decide this. Each rule compares extracted values with
arithmetic or with master data (vendors, purchase orders, invoices already received) and returns
Issues. Any issue sends the invoice to `needs_review`; with none it is `ready_for_approval`.
Either way a person approves it - nothing is paid automatically.
"""
import csv
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Iterable

from intake.models import Invoice, Issue, money

TOLERANCE = Decimal("0.02")          # rounding slack when comparing printed sums
PO_OVERRUN_PCT = Decimal("5")        # invoice may exceed the PO by this much before review


@dataclass(frozen=True)
class Vendor:
    vendor_id: str
    name: str
    currency: str


@dataclass(frozen=True)
class PurchaseOrder:
    po_number: str
    vendor_id: str
    approved_amount: Decimal
    status: str


@dataclass
class MasterData:
    vendors: dict[str, Vendor] = field(default_factory=dict)        # keyed by normalised name
    purchase_orders: dict[str, PurchaseOrder] = field(default_factory=dict)

    @classmethod
    def load(cls, data_dir: Path) -> "MasterData":
        md = cls()
        with open(data_dir / "vendors.csv", newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                md.vendors[_norm(r["name"])] = Vendor(r["vendor_id"], r["name"], r["currency"])
        with open(data_dir / "purchase_orders.csv", newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                md.purchase_orders[r["po_number"]] = PurchaseOrder(
                    r["po_number"], r["vendor_id"], Decimal(r["approved_amount"]), r["status"])
        return md


def _norm(name: str) -> str:
    return " ".join(name.lower().replace(".", "").replace(",", "").split())


def validate(inv: Invoice, md: MasterData, today: date,
             existing_keys: Iterable[tuple[str, str]] = ()) -> tuple[list[Issue], str | None]:
    """Returns (issues, matched vendor_id)."""
    issues: list[Issue] = []

    def add(code, fld, msg, severity="review"):
        issues.append(Issue(code=code, field=fld, message=msg, severity=severity))

    for f in inv.unreadable_fields:
        add("unreadable_field", f, f"{f} was missing or illegible on the document")

    # Arithmetic: lines, subtotal, total
    for i, line in enumerate(inv.line_items, start=1):
        expected = money(line.quantity * line.unit_price)
        if abs(expected - line.amount) > TOLERANCE:
            add("line_amount_mismatch", f"line_items[{i}]",
                f"line {i}: {line.quantity} x {line.unit_price} = {expected}, printed {line.amount}")
    line_sum = sum((l.amount for l in inv.line_items), Decimal(0))
    if abs(line_sum - inv.subtotal) > TOLERANCE:
        add("subtotal_mismatch", "subtotal", f"lines add up to {line_sum}, subtotal printed {inv.subtotal}")
    if abs(inv.subtotal + inv.tax - inv.total) > TOLERANCE:
        add("total_mismatch", "total",
            f"subtotal {inv.subtotal} + tax {inv.tax} = {inv.subtotal + inv.tax}, total printed {inv.total}")

    # Dates
    if inv.invoice_date is None:
        add("invalid_date", "invoice_date", "invoice date missing or not a valid date")
    elif inv.invoice_date > today:
        add("future_date", "invoice_date", f"invoice dated {inv.invoice_date}, after today ({today})")
    if inv.invoice_date and inv.due_date and inv.due_date < inv.invoice_date:
        add("due_before_invoice", "due_date", "due date is before the invoice date")

    # Vendor master
    vendor = md.vendors.get(_norm(inv.vendor_name))
    if vendor is None:
        add("unknown_vendor", "vendor_name", f"'{inv.vendor_name}' is not in the vendor master", "block")
    elif inv.currency != vendor.currency:
        add("currency_mismatch", "currency", f"invoice in {inv.currency}, vendor is set up for {vendor.currency}")

    # Purchase order match
    if not inv.po_number:
        add("missing_po", "po_number", "no purchase order referenced")
    else:
        po = md.purchase_orders.get(inv.po_number)
        if po is None:
            add("unknown_po", "po_number", f"{inv.po_number} not found", "block")
        else:
            if vendor and po.vendor_id != vendor.vendor_id:
                add("po_vendor_mismatch", "po_number", f"{po.po_number} belongs to vendor {po.vendor_id}", "block")
            if po.status != "open":
                add("po_not_open", "po_number", f"{po.po_number} is {po.status}", "block")
            limit = money(po.approved_amount * (1 + PO_OVERRUN_PCT / 100))
            if inv.subtotal > limit:
                add("over_po_amount", "subtotal",
                    f"subtotal {inv.subtotal} exceeds PO {po.approved_amount} (+{PO_OVERRUN_PCT}% = {limit})")

    # Duplicate invoice from the same vendor
    key = (_norm(inv.vendor_name), inv.invoice_number.upper())
    if key in set(existing_keys):
        add("duplicate_invoice", "invoice_number",
            f"invoice {inv.invoice_number} from {inv.vendor_name} was already received", "block")

    return issues, vendor.vendor_id if vendor else None


def duplicate_key(inv: Invoice) -> tuple[str, str]:
    return (_norm(inv.vendor_name), inv.invoice_number.upper())
