"""Extraction eval: how often does the extractor get each field right, and does the pipeline raise
the issues a human labeller expected?

Field accuracy compares normalised values (case-insensitive text, Decimal amounts, ISO dates).
Issue accuracy compares the set of issue codes the rules raised with the labelled set, so a
misread that hides a real problem (or invents one) shows up as a miss.
"""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from intake.extractor import ExtractionError, Extractor
from intake.models import ExtractedInvoice, Invoice, normalize
from intake.validation import MasterData, duplicate_key, validate

SCALAR_FIELDS = ["vendor_name", "invoice_number", "invoice_date", "due_date", "currency",
                 "po_number", "subtotal", "tax", "total"]


def _same(field_name: str, got: Invoice, want: Invoice) -> bool:
    a, b = getattr(got, field_name), getattr(want, field_name)
    if isinstance(a, str) and isinstance(b, str):
        return a.strip().casefold() == b.strip().casefold()
    return a == b


def _lines_match(got: Invoice, want: Invoice) -> bool:
    key = lambda l: (l.quantity.normalize(), l.unit_price, l.amount)   # descriptions vary in wording
    return sorted(map(key, got.line_items)) == sorted(map(key, want.line_items))


@dataclass
class EvalReport:
    documents: int = 0
    extraction_errors: list[str] = field(default_factory=list)
    field_correct: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    issue_exact: int = 0
    misses: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        n = max(self.documents - len(self.extraction_errors), 1)
        return {
            "documents": self.documents,
            "extraction_errors": self.extraction_errors,
            "field_accuracy": {f: round(self.field_correct[f] / n, 3) for f in SCALAR_FIELDS + ["line_items"]},
            "issue_set_accuracy": round(self.issue_exact / n, 3),
            "misses": self.misses,
        }


def run_eval(extractor: Extractor, invoices_dir: Path, labels: dict, master: MasterData, today: date) -> EvalReport:
    report = EvalReport()
    seen: list[tuple[str, str]] = []
    for doc_id in sorted(labels):        # sorted file order = arrival order, so duplicates are detectable
        report.documents += 1
        text = (invoices_dir / f"{doc_id}.txt").read_text(encoding="utf-8")
        want = normalize(ExtractedInvoice.model_validate(labels[doc_id]["fields"]))
        try:
            got = normalize(extractor.extract(doc_id, text))
        except ExtractionError as e:
            report.extraction_errors.append(f"{doc_id}: {e}")
            continue
        for f in SCALAR_FIELDS:
            if _same(f, got, want):
                report.field_correct[f] += 1
            else:
                report.misses.append(f"{doc_id}.{f}: got {getattr(got, f)!r}, want {getattr(want, f)!r}")
        if _lines_match(got, want):
            report.field_correct["line_items"] += 1
        else:
            report.misses.append(f"{doc_id}.line_items differ")

        issues, _ = validate(got, master, today, seen)
        got_codes, want_codes = {i.code for i in issues}, set(labels[doc_id]["expected_issues"])
        if got_codes == want_codes:
            report.issue_exact += 1
        else:
            report.misses.append(f"{doc_id}.issues: got {sorted(got_codes)}, want {sorted(want_codes)}")
        seen.append(duplicate_key(got))
    return report
