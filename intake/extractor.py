"""Extraction step: invoice text -> ExtractedInvoice.

ClaudeExtractor calls the Claude API with structured outputs, so the response is schema-valid JSON
parsed straight into a Pydantic model. The model only reads the document; every business decision
is made afterwards by deterministic rules in validation.py.

FixtureExtractor returns labelled answers from samples/labels.json. Tests and the offline demo use
it, so the rule engine, store and API can be exercised without an API key or network.
"""
import json
import os
from pathlib import Path
from typing import Protocol

import anthropic

from intake.models import ExtractedInvoice

DEFAULT_MODEL = "claude-opus-5-5"

SYSTEM_PROMPT = """You extract data from supplier invoices for an accounts-payable team.
Copy values exactly as printed. Convert dates to YYYY-MM-DD and amounts to plain numbers.
Do not correct arithmetic, even if the printed totals look wrong: the downstream checks need the
printed values. If a field is missing or illegible, list its name in unreadable_fields and use an
empty string or 0 instead of guessing."""


class ExtractionError(Exception):
    pass


class Extractor(Protocol):
    def extract(self, document_id: str, text: str) -> ExtractedInvoice: ...


class ClaudeExtractor:
    def __init__(self, client: anthropic.Anthropic | None = None, model: str | None = None):
        # Zero-arg client: ANTHROPIC_API_KEY, or an `ant auth login` profile. No key in code.
        self.client = client or anthropic.Anthropic()
        self.model = model or os.environ.get("INTAKE_MODEL") or DEFAULT_MODEL

    def extract(self, document_id: str, text: str) -> ExtractedInvoice:
        try:
            response = self.client.beta.messages.parse(
                model=self.model,
                max_tokens=16000,
                system=SYSTEM_PROMPT,
                output_config={"effort": "low"},          # reading a document, not reasoning
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",                     # retried on another model if declined
                messages=[{"role": "user", "content": f"<invoice id=\"{document_id}\">\n{text}\n</invoice>"}],
                output_format=ExtractedInvoice,
            )
        except anthropic.RateLimitError as e:
            raise ExtractionError("rate limited after SDK retries") from e
        except anthropic.APIStatusError as e:
            raise ExtractionError(f"API error {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise ExtractionError("could not reach the Claude API") from e

        if response.stop_reason == "refusal":
            raise ExtractionError("model declined to process this document")
        if response.stop_reason == "max_tokens" or response.parsed_output is None:
            raise ExtractionError(f"incomplete extraction (stop_reason={response.stop_reason})")
        return response.parsed_output


class FixtureExtractor:
    def __init__(self, labels_path: Path):
        self.labels = json.loads(labels_path.read_text(encoding="utf-8"))

    def extract(self, document_id: str, text: str) -> ExtractedInvoice:
        if document_id not in self.labels:
            raise ExtractionError(f"no fixture for {document_id}")
        return ExtractedInvoice.model_validate(self.labels[document_id]["fields"])
