"""Shared data format for every HOLDPOINT specialist.

One envelope shape goes in and out of every specialist, so the leveler's output
can feed compliance, and compliance can feed delivery risk.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

SCHEMA_VERSION = "holdpoint.v1"

SourceMode = Literal["text", "vision", "needs_transcription"]
ReasonCode = Literal[
    "low_confidence",
    "receipt_failed",
    "skeptic_objects",
    "missing_evidence",
    "ambiguous_scope",
    "entity_unknown",
    "budget_exhausted",
    "provider_failed",
]


# ---------------------------------------------------------------- documents
class Page(BaseModel):
    n: int = Field(description="1-based page number (or sheet index for spreadsheets)")
    text: str
    source_mode: SourceMode = "text"
    label: str | None = Field(None, description="Sheet name for spreadsheet pages")


class Table(BaseModel):
    name: str = Field(description="Sheet name, or table_N for DOCX/CSV tables")
    header: list[str]
    header_row: int = Field(description="1-based row number of the header in the source")
    rows: list[list[str]]
    row_numbers: list[int] = Field(description="1-based source row number for each row")

    def row_by_number(self, n: int) -> list[str] | None:
        for rn, row in zip(self.row_numbers, self.rows):
            if rn == n:
                return row
        if n == self.header_row:
            return self.header
        return None


class Document(BaseModel):
    id: str
    filename: str
    path: str
    sha256: str
    kind: Literal["pdf", "docx", "xlsx", "csv", "txt"]
    pages: list[Page]
    tables: list[Table] = []
    warnings: list[str] = []

    def page(self, n: int) -> Page | None:
        for p in self.pages:
            if p.n == n:
                return p
        return None

    def table(self, name: str) -> Table | None:
        for t in self.tables:
            if t.name.lower() == name.lower():
                return t
        return None

    @property
    def text(self) -> str:
        return "\n\n".join(p.text for p in self.pages)


class InputRef(BaseModel):
    doc_id: str
    filename: str
    sha256: str
    kind: str
    pages: int
    role: str = "unknown"
    vision_pages: list[int] = []
    untranscribed_pages: list[int] = []


# ------------------------------------------------------------------ evidence
class Receipt(BaseModel):
    doc_id: str
    page_or_row: str = Field(description='Page number as text ("3") or spreadsheet row ("Pricing!R12")')
    quote: str = Field(description="Verbatim quote, 40 words or fewer")
    verified: bool = False
    match_score: float = 0.0
    note: str | None = None


class Finding(BaseModel):
    id: str
    specialist: str
    kind: str
    subject: str | None = None
    claim: str
    status: str
    values: dict[str, Any] = {}
    receipts: list[Receipt] = []
    confidence: float = 0.0
    confidence_parts: dict[str, float] = {}
    hold_point_id: str | None = None
    skeptic: Literal["not_run", "agrees", "objects", "objection_unproven"] = "not_run"
    source_mode: SourceMode = "text"


class HoldPoint(BaseModel):
    id: str
    specialist: str
    reason_code: ReasonCode
    question_for_human: str
    options: list[str] = []
    blocking: list[str] = Field(default_factory=list, description="Finding ids or outputs this hold blocks")
    receipts: list[Receipt] = []
    status: Literal["open", "resolved"] = "open"
    resolved_by: str | None = None
    resolution: str | None = None
    resolved_at: str | None = None


class Metrics(BaseModel):
    seconds: float = 0.0
    calls: int = 0
    cache_hits: int = 0
    retries: int = 0
    failovers: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    list_price_reference_usd: float = 0.0
    list_price_reference_note: str = ""
    models: list[str] = []
    rate_limit_waits_s: float = 0.0


class Envelope(BaseModel):
    schema_version: str = SCHEMA_VERSION
    run_id: str
    specialist: str
    created_at: str
    status: Literal["complete", "partial", "failed"] = "complete"
    inputs: list[InputRef] = []
    findings: list[Finding] = []
    hold_points: list[HoldPoint] = []
    skipped: list[str] = Field(default_factory=list, description="Anything not read, and why")
    result: dict[str, Any] = Field(default_factory=dict, description="Specialist-specific structured result")
    outputs: dict[str, str] = Field(default_factory=dict, description="Generated files (relative paths)")
    upstream: list[str] = Field(default_factory=list, description="run_ids this run consumed")
    metrics: Metrics = Metrics()

    def open_holds(self) -> list[HoldPoint]:
        return [h for h in self.hold_points if h.status == "open"]


# ------------------------------------------------------------------ requests
class BidSpec(BaseModel):
    files: list[str]
    label: str | None = None


class LevelerRequest(BaseModel):
    project: str | None = None
    package: str | None = None
    spec_or_rfp_docs: list[str] = []
    bids: list[BidSpec] = []
    currency: str = "USD"
    as_of_date: str | None = None
    need_by_date: str | None = None
    critical_items: list[str] = Field(default_factory=list, description="Extra scope names to treat as critical")


class ComplianceRequest(BaseModel):
    spec_docs: list[str]
    submittal_docs: list[str]
    vendor: str | None = None
    upstream_run_id: str | None = None


class Assumption(BaseModel):
    name: str
    low: float
    high: float
    unit: str = "days"
    note: str = "assumption, not data"


class DeliveryRequest(BaseModel):
    schedule_file: str
    po_file: str
    as_of_date: str
    transit_days: Assumption = Assumption(name="transit_days", low=3, high=10)
    resubmittal_cycle_days: Assumption = Assumption(name="resubmittal_cycle_days", low=14, high=28)
    extra_commitments: list[dict[str, Any]] = Field(
        default_factory=list, description="Proposed commitments from upstream specialists (e.g. leveler award)"
    )
    upstream_run_id: str | None = None


class ChainRequest(BaseModel):
    leveler: LevelerRequest
    submittal_docs: list[str] = []
    schedule_file: str | None = None
    po_file: str | None = None
    as_of_date: str | None = None


class Resolution(BaseModel):
    run_id: str
    hold_point_id: str
    choice: str
    resolved_by: str = "human"
    note: str | None = None


ALL_SCHEMA_MODELS: dict[str, type[BaseModel]] = {
    "document": Document,
    "receipt": Receipt,
    "finding": Finding,
    "hold_point": HoldPoint,
    "envelope": Envelope,
    "leveler_request": LevelerRequest,
    "compliance_request": ComplianceRequest,
    "delivery_request": DeliveryRequest,
    "chain_request": ChainRequest,
    "resolution": Resolution,
}
