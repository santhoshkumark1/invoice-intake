# Invoice Intake

An accounts-payable intake service: **Claude reads supplier invoices, deterministic rules check them against vendor and purchase-order master data, and a person approves every one.**

The design point: the language model only *reads*. It never decides whether an invoice is OK. Every decision comes from arithmetic and master-data checks that are testable and explainable to an auditor, and the eval harness measures how often the extraction is right before anyone trusts it.

```mermaid
flowchart LR
    A[Invoice text / OCR] --> B[Claude extraction<br/>structured outputs]
    B --> C[Normalise<br/>Decimal money, ISO dates]
    C --> D{Deterministic checks}
    M[(Vendor master<br/>Purchase orders<br/>Prior invoices)] --> D
    D -- no issues --> E[ready_for_approval]
    D -- issues --> F[needs_review]
    E --> G[AP clerk or manager approves]
    F --> H[AP manager approves with a note<br/>or rejects]
    G --> L[(Append-only audit log)]
    H --> L
```

## What it does

| Step | How |
|---|---|
| Extract | `client.beta.messages.parse` with a Pydantic schema, so the response is validated JSON. Low effort (reading, not reasoning). Server-side refusal fallback enabled. The prompt says to copy printed values and **not fix arithmetic**, and to list unreadable fields instead of guessing. |
| Normalise | Floats from the schema become `Decimal` (half-up to cents) and dates become `date`. Unparseable dates are flagged, never guessed. |
| Check | Line math, subtotal, total, future dates, due-before-invoice, unknown vendor, currency, missing / unknown / closed PO, vendor-PO mismatch, PO overrun beyond 5%, duplicate invoice number per vendor. |
| Route | No issues: `ready_for_approval`. Any issue: `needs_review`. Issues marked `block` (unknown vendor, closed PO, duplicate...) can only be rejected. |
| Approve | Header-based roles. Clerks approve clean invoices. Only managers approve flagged ones, with a written reason. Rejection always needs a reason. Optimistic locking (version column) prevents double decisions. |
| Audit | Every ingest and decision is logged with actor, time, status before/after and note. SQLite triggers make the log append-only. |

## Run it

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest -q                                   # 23 tests, no API key needed

# API with the labelled fixtures instead of Claude (no key needed)
INTAKE_OFFLINE=1 INTAKE_TODAY=2026-10-12 uvicorn intake.api:app --reload
# open http://localhost:8000/docs

# Real extraction with Claude
ant auth login          # or: export ANTHROPIC_API_KEY=...
uvicorn intake.api:app --reload
```

### Evaluate extraction

```bash
python scripts/run_eval.py --offline   # checks the harness itself (expects 100%)
python scripts/run_eval.py             # calls Claude on the 6 sample invoices (costs a few cents)
```

The eval reports per-field accuracy and whether the rules raised exactly the labelled issues. That second number is the one that matters: a misread total that hides a real arithmetic error is worse than a misread description, and the eval catches it (see `test_eval_harness_catches_a_misread_total`).

## Sample invoices

Six synthetic invoices (all companies fictional), each built to exercise one path:

| File | Expected result |
|---|---|
| `inv_01_clean` | ready for approval |
| `inv_02_bad_math` | total does not equal subtotal + tax |
| `inv_03_unknown_vendor` | vendor not in master, no PO |
| `inv_04_over_po` | subtotal exceeds PO by more than 5% |
| `inv_05_closed_po` | PO is closed (blocking) |
| `inv_06_duplicate` | same vendor and invoice number as inv_01 (blocking) |

## Layout

```
intake/
  models.py      extraction schema, normalised invoice, issues
  extractor.py   ClaudeExtractor (structured outputs) and FixtureExtractor (offline)
  validation.py  deterministic checks against master data
  service.py     ingest pipeline and approval rules
  store.py       SQLite store, optimistic locking, append-only audit log
  api.py         FastAPI endpoints
  evals.py       field and issue-set accuracy
data/            vendor master, purchase orders, users
samples/         invoices and labelled ground truth
```

## Production notes

- **PDFs and scans:** send PDFs to Claude as `document` blocks instead of text; keep the same schema and checks.
- **Master data:** read vendors and POs from the ERP's reporting replica (read-only), not CSVs.
- **Auth:** replace the `X-User-Id` header with SSO and roles from the identity provider.
- **Storage:** Postgres with the audit table on a role that can only insert.
- **Monitoring:** extraction error rate, share of invoices needing review by issue code, time from intake to decision, eval accuracy on a weekly labelled sample.
- **Cost:** batch non-urgent invoices with the Message Batches API (half price) and cache the system prompt.
