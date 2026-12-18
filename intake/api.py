"""HTTP API. Run: uvicorn intake.api:app --reload  (Swagger UI at /docs)."""
import os
from datetime import date
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from intake.extractor import ClaudeExtractor, ExtractionError, FixtureExtractor
from intake.service import AccessDenied, IntakeService, load_users
from intake.store import ConflictError, Store
from intake.validation import MasterData

ROOT = Path(__file__).resolve().parent.parent


def build_service() -> IntakeService:
    extractor = (FixtureExtractor(ROOT / "samples" / "labels.json")
                 if os.environ.get("INTAKE_OFFLINE") == "1" else ClaudeExtractor())
    today = date.fromisoformat(os.environ["INTAKE_TODAY"]) if os.environ.get("INTAKE_TODAY") else date.today()
    return IntakeService(extractor, Store(os.environ.get("INTAKE_DB_PATH") or ":memory:"),
                         MasterData.load(ROOT / "data"), load_users(ROOT / "data" / "users.csv"), today)


app = FastAPI(title="Invoice Intake", description="AI extraction, deterministic checks, human approval.")
service = build_service()


class IngestRequest(BaseModel):
    document_id: str
    text: str


class DecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    version: int
    note: str = ""


@app.post("/invoices", status_code=201)
def ingest(body: IngestRequest):
    try:
        return service.ingest(body.document_id, body.text)
    except ExtractionError as e:
        raise HTTPException(502, f"extraction failed: {e}")


@app.get("/invoices")
def list_invoices(status: Optional[str] = None):
    return service.store.list_invoices(status)


@app.get("/invoices/{invoice_id}")
def get_invoice(invoice_id: int):
    inv = service.store.get(invoice_id)
    if inv is None:
        raise HTTPException(404, "not found")
    return inv


@app.post("/invoices/{invoice_id}/decision")
def decide(invoice_id: int, body: DecisionRequest, x_user_id: Optional[str] = Header(default=None)):
    try:
        return service.decide(invoice_id, x_user_id, body.decision, body.version, body.note)
    except AccessDenied as e:
        raise HTTPException(403, str(e))
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ConflictError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/invoices/{invoice_id}/audit")
def audit(invoice_id: int):
    return service.store.audit(invoice_id)
