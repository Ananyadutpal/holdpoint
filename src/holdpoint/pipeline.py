"""Shared steps every specialist uses: document prep (incl. scans), receipts, skeptic, finalise."""
from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from .confidence import below_threshold, score
from .entities import EntityGuard
from .ingest import ingest_many, page_batches, render_pages, render_pdf_page_png
from .llm import LLMClient
from .models import Document, Envelope, Finding, InputRef, Receipt
from .run import Holds, Run
from .verify import verify


# ------------------------------------------------------------ LLM-facing bits
class RawReceipt(BaseModel):
    doc_id: str = ""
    page_or_row: str = Field("", description='page number like "3", or spreadsheet row like "Pricing!R12"')
    quote: str = Field("", description="verbatim text copied exactly from the document, 40 words max")

    @field_validator("page_or_row", mode="before")
    @classmethod
    def _s(cls, v):
        return "" if v is None else str(v)

    @field_validator("doc_id", "quote", mode="before")
    @classmethod
    def _s2(cls, v):
        return "" if v is None else str(v)

    def to_receipt(self, default_doc: str | None = None) -> Receipt:
        return Receipt(doc_id=self.doc_id or (default_doc or ""), page_or_row=self.page_or_row, quote=self.quote)


class Transcription(BaseModel):
    text: str = ""
    legible: bool = True


RECEIPT_RULES = (
    "Every receipt quote must be copied character-for-character from the document text shown, "
    "40 words or fewer, from the page you cite. For spreadsheet rows cite the row tag exactly as shown "
    "(e.g. Pricing!R12) and quote the cell values separated by ' | '. Never paraphrase inside a quote. "
    "Never name a vendor, product, model number or standard that is not in the documents."
)


# -------------------------------------------------------------- doc preparation
def prepare_docs(paths: list[str], run: Run, llm: LLMClient | None, holds: Holds, roles: dict[str, str] | None = None,
                 preloaded: dict[str, Document] | None = None) -> tuple[dict[str, Document], list[InputRef], list[str]]:
    """Ingest, transcribe scans with vision when we can, and say plainly what we could not read.
    `preloaded` maps a path to an already-ingested (possibly mutated) Document; selftest uses it."""
    run.step("ingest")
    docs = ingest_many([p for p in paths if not (preloaded and p in preloaded)])
    for p, d in (preloaded or {}).items():
        if p in paths:
            docs[d.id] = d.model_copy(deep=True)
    skipped: list[str] = []
    for d in docs.values():
        for pg in d.pages:
            if pg.source_mode != "needs_transcription":
                continue
            if llm and llm.available and llm.supports_vision and d.kind == "pdf":
                img = render_pdf_page_png(d.path, pg.n)
                out, err = llm.json_call(
                    task=f"transcribe:{d.id}:p{pg.n}",
                    system="You transcribe scanned construction documents verbatim. You never summarise or correct.",
                    user=("Transcribe every word and number on this scanned page exactly as printed, keeping line breaks, "
                          "footnote markers and table rows (cells separated by ' | '). Write [illegible] for anything you cannot read."),
                    schema=Transcription, tier="main", images=[img], max_tokens=4096,
                )
                if out and out.text.strip():
                    pg.text, pg.source_mode = out.text, "vision"
                    run.audit("vision_transcription", doc=d.id, page=pg.n, chars=len(out.text), legible=out.legible)
                    continue
                reason = err or "empty transcription"
            else:
                reason = "the configured provider has no vision input"
            msg = f"{d.filename} p.{pg.n} is a scan and was not transcribed ({reason})."
            skipped.append(msg)
            holds.open(f"scan:{d.id}:{pg.n}", "missing_evidence",
                       f"{d.filename} page {pg.n} is a scan we could not read ({reason}). Anything on it is invisible to us. "
                       f"Read it yourself, or supply a text version.",
                       options=["I've read it: nothing material", "Material terms on it: re-run with a text copy"],
                       blocking=[d.id])
    inputs = []
    for d in docs.values():
        inputs.append(InputRef(doc_id=d.id, filename=d.filename, sha256=d.sha256, kind=d.kind, pages=len(d.pages),
                               role=(roles or {}).get(d.path, "unknown"),
                               vision_pages=[p.n for p in d.pages if p.source_mode == "vision"],
                               untranscribed_pages=[p.n for p in d.pages if p.source_mode == "needs_transcription"]))
    save_docs(run, docs)
    return docs, inputs, skipped


def save_docs(run: Run, docs: dict[str, Document]) -> None:
    run.save_state("docs", {k: v.model_dump() for k, v in docs.items()})


def load_docs(run: Run) -> dict[str, Document]:
    data = run.load_state("docs") or {}
    return {k: Document.model_validate(v) for k, v in data.items()}


def doc_text_batches(doc: Document) -> list[str]:
    return [render_pages(b, doc.id) for b in page_batches(doc)]


# ------------------------------------------------------------------- receipts
def check_receipts(raws: list[RawReceipt] | list[Receipt], docs: dict[str, Document], default_doc: str | None = None
                   ) -> list[Receipt]:
    out = []
    for r in raws:
        rec = r.to_receipt(default_doc) if isinstance(r, RawReceipt) else r
        if not rec.quote.strip():
            continue
        out.append(verify(rec, docs))
    return out


def is_vision(receipts: list[Receipt], docs: dict[str, Document]) -> bool:
    for r in receipts:
        d = docs.get(r.doc_id)
        if d and r.page_or_row.isdigit():
            pg = d.page(int(r.page_or_row))
            if pg and pg.source_mode == "vision":
                return True
    return False


# -------------------------------------------------------------------- skeptic
class Review(BaseModel):
    finding_id: str
    verdict: str = Field("agree", description='"agree" or "object"')
    reason: str = ""
    quote: str = Field("", description="verbatim text that contradicts the claim (required to object)")
    page_or_row: str = ""

    @field_validator("page_or_row", "quote", "reason", mode="before")
    @classmethod
    def _s(cls, v):
        return "" if v is None else str(v)


class SkepticOut(BaseModel):
    reviews: list[Review] = []


SKEPTIC_SYSTEM = (
    "You are a skeptical senior estimator checking a junior's reading of a document. For each claim, try hard to "
    "REFUTE it using only the document text given: look in footnotes, notes, exclusions, clarifications, terms and "
    "conditions, and small print. Object only if you can quote text that contradicts the claim. If nothing "
    "contradicts it, answer agree. Do not object to wording or style. " + RECEIPT_RULES
)


def skeptic_review(llm: LLMClient, doc: Document, claims: list[tuple[str, str]], docs: dict[str, Document],
                   context_note: str = "") -> dict[str, tuple[str, Receipt | None, str]]:
    """Returns {finding_id: (skeptic_state, objection_receipt, reason)}."""
    results: dict[str, tuple[str, Receipt | None, str]] = {fid: ("agrees", None, "") for fid, _ in claims}
    if not claims or not llm.available:
        return {fid: ("not_run", None, "") for fid, _ in claims}
    claim_txt = "\n".join(f"- {fid}: {c}" for fid, c in claims)
    ran_any = False
    for bi, batch in enumerate(doc_text_batches(doc)):
        out, err = llm.json_call(
            task=f"skeptic:{doc.id}:b{bi}", system=SKEPTIC_SYSTEM, tier="fast", schema=SkepticOut, max_tokens=4096,
            user=f"{context_note}\nCLAIMS about document {doc.id}:\n{claim_txt}\n\nDOCUMENT TEXT:\n{batch}\n\n"
                 f"Return one review per claim id.",
        )
        if out is None:
            continue
        ran_any = True
        for rv in out.reviews:
            if rv.finding_id not in results:
                continue
            if rv.verdict.strip().lower().startswith("obj"):
                rec = verify(Receipt(doc_id=doc.id, page_or_row=rv.page_or_row, quote=rv.quote), docs) if rv.quote else None
                if rec and rec.verified:
                    results[rv.finding_id] = ("objects", rec, rv.reason)
                elif results[rv.finding_id][0] != "objects":
                    results[rv.finding_id] = ("objection_unproven", rec, rv.reason)
    if not ran_any:
        return {fid: ("not_run", None, "") for fid, _ in claims}
    return results


# ------------------------------------------------------------------- finalise
def finalize_finding(f: Finding, self_rating: float, docs: dict[str, Document], holds: Holds,
                     agreement: bool | None = None, hold_question: str | None = None, hold_key: str | None = None,
                     options: list[str] | None = None, absence_checked: bool = False) -> Finding:
    """Score, then open a hold point for failed receipts / low confidence, unless one is already open
    for this finding. `absence_checked`: a 'not mentioned' finding whose absence Python confirmed by search."""
    vision = is_vision(f.receipts, docs)
    f.source_mode = "vision" if vision else f.source_mode
    c, parts = score(self_rating, f.receipts, f.skeptic, agreement, vision, receipt_override=1.0 if absence_checked else None)
    if absence_checked:
        parts["absence_search"] = 1.0
    f.confidence, f.confidence_parts = c, parts
    k = hold_key or f.id
    if f.hold_point_id or absence_checked:
        return f
    if f.receipts and not all(r.verified for r in f.receipts):
        h = holds.open(k + ":receipt", "receipt_failed",
                       hold_question or f"We could not find the quoted text behind this in the source: “{f.claim}”. Check it.",
                       options=options, blocking=[f.id], receipts=f.receipts)
        f.hold_point_id = f.hold_point_id or h.id
    elif not f.receipts and f.kind not in ("computed",):
        h = holds.open(k + ":noreceipt", "missing_evidence",
                       hold_question or f"No source quote backs this: “{f.claim}”.", options=options, blocking=[f.id])
        f.hold_point_id = f.hold_point_id or h.id
    elif below_threshold(c) and vision and parts.get("vision_cap") and not hold_question:
        # one hold per scanned page, not one per finding read from it
        vr = next(r for r in f.receipts if r.page_or_row.isdigit() and r.doc_id in docs
                  and getattr(docs[r.doc_id].page(int(r.page_or_row)), "source_mode", "") == "vision")
        d = docs[vr.doc_id]
        h = holds.open(f"vision:{d.id}:{vr.page_or_row}", "low_confidence",
                       f"{d.filename} p.{vr.page_or_row} is a scan we read with vision, so everything from it is capped at "
                       f"0.70. Check the page and confirm what we read:", options=["Accept as read", "Reject these readings"],
                       blocking=[f.id], receipts=[vr])
        if f.claim not in h.question_for_human:
            h.question_for_human += f" • {f.claim}"
        f.hold_point_id = h.id
    elif below_threshold(c):
        why = "it rests on a vision transcription" if vision and parts.get("vision_cap") else "confidence is low"
        h = holds.open(k + ":conf", "low_confidence",
                       hold_question or f"We read this but {why} ({c:.2f}): “{f.claim}”. Confirm.",
                       options=options, blocking=[f.id], receipts=f.receipts)
        f.hold_point_id = f.hold_point_id or h.id
    return f


def guard_findings(findings: list[Finding], guard: EntityGuard, holds: Holds) -> None:
    for f in findings:
        res = guard.guard(f.claim)
        if res.unknown:
            f.claim = res.text
            h = holds.open(f"entity:{f.id}", "entity_unknown",
                           f"An output named something that is not in any input document ({', '.join(res.unknown)}). "
                           f"We removed it. Check the finding.", blocking=[f.id])
            f.hold_point_id = f.hold_point_id or h.id
            f.confidence = min(f.confidence, 0.5)


def attach_resolutions(findings: list[Finding], holds: Holds) -> None:
    """A finding confirmed by a human is human_confirmed; one rejected is marked rejected."""
    by_id = {h.id: h for h in holds.all()}
    for f in findings:
        h = by_id.get(f.hold_point_id or "")
        if h and h.status == "resolved":
            choice = (h.resolution or "").lower()
            if choice.startswith("reject"):
                f.status = "rejected_by_human"
            else:
                f.values["human_confirmed"] = True
                f.confidence_parts["human"] = 1.0
                f.confidence = max(f.confidence, 0.99)


def write_envelope_json(env: Envelope, path: Path) -> None:
    path.write_text(env.model_dump_json(indent=1), encoding="utf-8")


def resolutions_for(run: Run) -> dict[str, dict]:
    return run.load_state("resolutions") or {}


def dump(obj) -> str:
    return json.dumps(obj, indent=1, default=str)
