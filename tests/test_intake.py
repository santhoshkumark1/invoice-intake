import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from intake.evals import run_eval
from intake.extractor import ClaudeExtractor, ExtractionError, FixtureExtractor
from intake.models import ExtractedInvoice, normalize
from intake.service import AccessDenied, IntakeService, load_users
from intake.store import ConflictError, Store
from intake.validation import MasterData, validate

ROOT = Path(__file__).resolve().parent.parent
LABELS_PATH = ROOT / "samples" / "labels.json"
LABELS = json.loads(LABELS_PATH.read_text())
MASTER = MasterData.load(ROOT / "data")
TODAY = date(2026, 10, 12)


def invoice(doc_id, **overrides):
    fields = {**LABELS[doc_id]["fields"], **overrides}
    return normalize(ExtractedInvoice.model_validate(fields))


def codes(inv, existing=()):
    return {i.code for i in validate(inv, MASTER, TODAY, existing)[0]}


@pytest.fixture
def svc():
    return IntakeService(FixtureExtractor(LABELS_PATH), Store(), MASTER, load_users(ROOT / "data" / "users.csv"), TODAY)


def ingest(svc, doc_id):
    return svc.ingest(doc_id, (ROOT / "samples" / "invoices" / f"{doc_id}.txt").read_text())


# --- validation rules ------------------------------------------------------------

@pytest.mark.parametrize("doc_id", [d for d in LABELS if d != "inv_06_duplicate"])
def test_each_sample_raises_exactly_the_labelled_issues(doc_id):
    assert codes(invoice(doc_id)) == set(LABELS[doc_id]["expected_issues"])


def test_line_arithmetic_checked():
    lines = LABELS["inv_01_clean"]["fields"]["line_items"]
    bad = [dict(lines[0], amount=999.0)] + lines[1:]
    assert "line_amount_mismatch" in codes(invoice("inv_01_clean", line_items=bad))


def test_future_dated_invoice_flagged():
    assert "future_date" in codes(invoice("inv_01_clean", invoice_date="2026-12-01"))


def test_unparseable_date_is_flagged_not_guessed():
    assert "invalid_date" in codes(invoice("inv_01_clean", invoice_date="5th of Oct"))


def test_vendor_match_ignores_case_and_punctuation():
    assert "unknown_vendor" not in codes(invoice("inv_04_over_po", vendor_name="Summit Valve Co"))


def test_po_overrun_within_tolerance_is_fine():
    # PO-55120 is 1500.00; 5% tolerance allows up to 1575.00
    assert "over_po_amount" not in codes(invoice("inv_01_clean", subtotal=1575.00, total=1575.00, tax=0,
                                                 line_items=[{"description": "x", "quantity": 1,
                                                              "unit_price": 1575.0, "amount": 1575.0}]))


def test_unreadable_fields_go_to_review():
    assert "unreadable_field" in codes(invoice("inv_01_clean", unreadable_fields=["due_date"]))


# --- pipeline, roles, audit --------------------------------------------------------

def test_clean_invoice_is_ready_but_still_needs_a_person(svc):
    inv = ingest(svc, "inv_01_clean")
    assert inv["status"] == "ready_for_approval"
    done = svc.decide(inv["id"], "AP1", "approved", inv["version"])
    assert done["status"] == "approved"


def test_duplicate_detected_against_earlier_invoice(svc):
    ingest(svc, "inv_01_clean")
    dup = ingest(svc, "inv_06_duplicate")
    assert dup["status"] == "needs_review"
    assert any(i["code"] == "duplicate_invoice" for i in dup["issues"])


def test_blocking_issue_cannot_be_approved_even_by_manager(svc):
    inv = ingest(svc, "inv_05_closed_po")
    with pytest.raises(AccessDenied):
        svc.decide(inv["id"], "MGR1", "approved", inv["version"], note="looks fine")
    rejected = svc.decide(inv["id"], "MGR1", "rejected", inv["version"], note="PO is closed")
    assert rejected["status"] == "rejected"


def test_review_item_needs_manager_and_a_note(svc):
    inv = ingest(svc, "inv_04_over_po")
    with pytest.raises(AccessDenied):
        svc.decide(inv["id"], "AP1", "approved", inv["version"], note="ok")
    with pytest.raises(ValueError):
        svc.decide(inv["id"], "MGR1", "approved", inv["version"])
    assert svc.decide(inv["id"], "MGR1", "approved", inv["version"], note="PO amendment pending")["status"] == "approved"


def test_unknown_user_and_missing_reason_refused(svc):
    inv = ingest(svc, "inv_01_clean")
    with pytest.raises(AccessDenied):
        svc.decide(inv["id"], None, "approved", inv["version"])
    with pytest.raises(ValueError):
        svc.decide(inv["id"], "AP1", "rejected", inv["version"])


def test_stale_version_cannot_double_approve(svc):
    inv = ingest(svc, "inv_01_clean")
    svc.decide(inv["id"], "AP1", "approved", inv["version"])
    with pytest.raises((ConflictError, AccessDenied)):
        svc.decide(inv["id"], "AP2", "approved", inv["version"])


def test_audit_log_records_and_is_append_only(svc):
    inv = ingest(svc, "inv_01_clean")
    svc.decide(inv["id"], "AP1", "approved", inv["version"])
    trail = svc.store.audit(inv["id"])
    assert [(t["actor"], t["status_before"], t["status_after"]) for t in trail] == [
        ("system", None, "ready_for_approval"), ("AP1", "ready_for_approval", "approved")]
    with pytest.raises(Exception, match="append-only"):
        svc.store.db.execute("DELETE FROM audit_log")


# --- extractor error handling (stubbed client, no network) ------------------------

def stub_client(stop_reason, parsed):
    response = SimpleNamespace(stop_reason=stop_reason, parsed_output=parsed)
    parse = lambda **kwargs: response
    return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse)))


def test_refusal_becomes_extraction_error():
    with pytest.raises(ExtractionError, match="declined"):
        ClaudeExtractor(client=stub_client("refusal", None)).extract("d", "text")


def test_truncated_output_becomes_extraction_error():
    with pytest.raises(ExtractionError, match="incomplete"):
        ClaudeExtractor(client=stub_client("max_tokens", None)).extract("d", "text")


def test_successful_parse_is_returned():
    parsed = ExtractedInvoice.model_validate(LABELS["inv_01_clean"]["fields"])
    assert ClaudeExtractor(client=stub_client("end_turn", parsed)).extract("d", "t") is parsed


# --- eval harness ----------------------------------------------------------------

def test_eval_harness_scores_perfect_extractor_at_100_percent():
    s = run_eval(FixtureExtractor(LABELS_PATH), ROOT / "samples" / "invoices", LABELS, MASTER, TODAY).summary()
    assert s["issue_set_accuracy"] == 1.0 and all(v == 1.0 for v in s["field_accuracy"].values())


def test_eval_harness_catches_a_misread_total():
    class Misreads(FixtureExtractor):
        def extract(self, doc_id, text):
            x = super().extract(doc_id, text)
            return x.model_copy(update={"total": 4144.14}) if doc_id == "inv_02_bad_math" else x

    s = run_eval(Misreads(LABELS_PATH), ROOT / "samples" / "invoices", LABELS, MASTER, TODAY).summary()
    assert s["field_accuracy"]["total"] < 1.0
    assert any("inv_02_bad_math.issues" in m for m in s["misses"])   # the misread hid a real problem
