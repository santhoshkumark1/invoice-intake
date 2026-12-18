"""Intake pipeline and review rules, independent of the web layer."""
import csv
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Optional

from intake.extractor import Extractor
from intake.models import normalize
from intake.store import Store
from intake.validation import MasterData, duplicate_key, validate


class AccessDenied(Exception):
    pass


@dataclass(frozen=True)
class User:
    user_id: str
    name: str
    role: str


def load_users(path: Path) -> dict[str, User]:
    with open(path, newline="", encoding="utf-8") as f:
        return {r["user_id"]: User(r["user_id"], r["name"], r["role"]) for r in csv.DictReader(f)}


class IntakeService:
    def __init__(self, extractor: Extractor, store: Store, master: MasterData,
                 users: dict[str, User], today: date):
        self.extractor, self.store, self.master, self.users, self.today = extractor, store, master, users, today

    def ingest(self, document_id: str, text: str, actor: str = "system") -> dict:
        invoice = normalize(self.extractor.extract(document_id, text))
        issues, vendor_id = validate(invoice, self.master, self.today, self.store.existing_keys())
        status = "needs_review" if issues else "ready_for_approval"
        vendor_key, number = duplicate_key(invoice)
        invoice_id = self.store.add(document_id, vendor_key, number, vendor_id, status,
                                    invoice.model_dump(mode="json"), [i.model_dump() for i in issues], actor)
        return self.store.get(invoice_id)

    def decide(self, invoice_id: int, user_id: Optional[str], decision: str, version: int,
               note: str = "") -> dict:
        """Who may decide:
        - ready_for_approval: any AP clerk or manager.
        - needs_review: managers only, and approving it needs a note explaining why the issues are OK.
        - an issue with severity 'block' (unknown vendor, closed PO, duplicate...) can only be rejected.
        Rejecting always needs a reason.
        """
        user = self.users.get(user_id or "")
        if user is None:
            raise AccessDenied("unknown or missing X-User-Id")
        inv = self.store.get(invoice_id)
        if inv is None:
            raise LookupError(f"invoice {invoice_id} not found")
        if inv["status"] not in ("ready_for_approval", "needs_review"):
            raise AccessDenied(f"invoice is already {inv['status']}")
        if decision not in ("approved", "rejected"):
            raise ValueError("decision must be 'approved' or 'rejected'")
        if decision == "rejected":
            if not note.strip():
                raise ValueError("a rejection needs a reason")
        else:
            if any(i["severity"] == "block" for i in inv["issues"]):
                raise AccessDenied("invoice has blocking issues and can only be rejected")
            if inv["status"] == "needs_review":
                if user.role != "ap_manager":
                    raise AccessDenied("only an AP manager can approve an invoice with open issues")
                if not note.strip():
                    raise ValueError("explain why the flagged issues are acceptable")
        return self.store.decide(invoice_id, version, user.user_id, decision, note.strip())
