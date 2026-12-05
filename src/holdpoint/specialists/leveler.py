"""Bid Leveler. Lines bids up on a common scope, finds exclusions wherever they hide,
re-adds every bid in Python, prices gaps only from evidence, and refuses to recommend
an award it can't defend.

Two phases:
  extract()  model calls -> verified facts, saved to the run dir
  compute()  pure Python from those facts + human resolutions -> Envelope
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from dateutil import parser as dparser
from pydantic import BaseModel, Field, field_validator

from ..config import trust
from ..entities import EntityGuard
from ..llm import LLMClient
from ..models import BidSpec, Document, Envelope, Finding, LevelerRequest, Receipt
from ..pipeline import (RECEIPT_RULES, RawReceipt, attach_resolutions, check_receipts, doc_text_batches,
                        finalize_finding, guard_findings, load_docs, prepare_docs, skeptic_review)
from ..run import Holds, Run, now_iso, write_envelope
from ..scan import hints_text, mentions, scan
from ..textnorm import amount_in_text, key, poss
from ..verify import verify

SPECIALIST = "bid_leveler"
SUPPORTED_EXT = {".pdf", ".docx", ".xlsx", ".xlsm", ".csv", ".txt", ".md"}
SPEC_NAME_RE = re.compile(r"(spec|rfp|rfq|itb|scope|section|requirements|tender|invitation)", re.I)
SKIP_DIR_RE = re.compile(r"(submittal|schedule|po[_ -]?log|purchase|award|output|runs?)$", re.I)
STATUSES = ["included", "excluded", "by_others", "allowance", "not_mentioned", "ambiguous"]
GAP_STATUSES = {"excluded", "by_others", "not_mentioned", "ambiguous"}


# ------------------------------------------------------------- LLM schemas
def _money(v: Any) -> Any:
    if v is None or isinstance(v, (int, float)):
        return v
    s = str(v).strip().lower().replace(",", "").replace("$", "").replace("usd", "").strip()
    if not s or s in ("null", "none", "n/a", "-", "included", "incl"):
        return None
    mult = 1000 if s.endswith("k") else 1
    s = s.rstrip("k").strip()
    try:
        return float(s) * mult
    except ValueError:
        return None


class ScopeItemRaw(BaseModel):
    name: str
    description: str = ""
    critical: bool = False
    receipt: RawReceipt = RawReceipt()


class BidRequirementRaw(BaseModel):
    type: str = Field(description="validity | warranty | need_by | lead_time | other")
    value: float | None = None
    unit: str = Field("", description="days | weeks | months | date")
    date: str = ""
    summary: str = ""
    receipt: RawReceipt = RawReceipt()

    _v = field_validator("value", mode="before")(lambda cls, v: _money(v))


class ScopeOut(BaseModel):
    items: list[ScopeItemRaw] = []
    bid_requirements: list[BidRequirementRaw] = []


class LineItemRaw(BaseModel):
    description: str
    amount: float | None = None
    kind: str = Field("base", description="base | option | alternate | allowance | tax | subtotal | total | unit_rate")
    scope_ids: list[str] = []
    receipt: RawReceipt = RawReceipt()

    _v = field_validator("amount", mode="before")(lambda cls, v: _money(v))


class CoverageRaw(BaseModel):
    scope_id: str
    status: str = Field(description="included | excluded | by_others | allowance | not_mentioned | ambiguous")
    price: float | None = Field(None, description="the item's own price if the bid states one")
    priced_as: str = Field("", description="line | option | allowance | lump | ''")
    note: str = ""
    receipt: RawReceipt | None = None
    confidence: float = 0.8

    _v = field_validator("price", mode="before")(lambda cls, v: _money(v))


class ConditionRaw(BaseModel):
    type: str = Field(description="validity | payment | escalation | freight | lead_time | warranty | liquidated_damages | taxes | bonds | assumption | clarification | exclusion")
    summary: str
    value: float | None = None
    unit: str = Field("", description="days | weeks | months | percent | ''")
    receipt: RawReceipt = RawReceipt()
    confidence: float = 0.8

    _v = field_validator("value", mode="before")(lambda cls, v: _money(v))


class BidExtraction(BaseModel):
    vendor_name: str = ""
    vendor_receipt: RawReceipt = RawReceipt()
    bid_date: str = ""
    stated_total: float | None = None
    total_receipt: RawReceipt | None = None
    currency: str = ""
    line_items: list[LineItemRaw] = []
    coverage: list[CoverageRaw] = []
    conditions: list[ConditionRaw] = []
    lead_time_weeks_low: float | None = None
    lead_time_weeks_high: float | None = None
    lead_time_receipt: RawReceipt | None = None

    _v = field_validator("stated_total", "lead_time_weeks_low", "lead_time_weeks_high", mode="before")(lambda cls, v: _money(v))


class DocRole(BaseModel):
    doc_id: str
    role: str = Field(description="spec | bid | other")
    confidence: float = 0.5


class DocRoles(BaseModel):
    docs: list[DocRole] = []


# --------------------------------------------------------- request handling
def request_from_path(path: str | Path) -> tuple[LevelerRequest, Path]:
    p = Path(path)
    if p.is_file() and p.suffix.lower() == ".json":
        data = json.loads(p.read_text(encoding="utf-8"))
        if "leveler_manifest" in data:  # a chain file
            return request_from_path(p.parent / data["leveler_manifest"])
        return LevelerRequest.model_validate(data), p.parent
    if p.is_dir() and (p / "manifest.json").exists():
        return request_from_path(p / "manifest.json")
    if not p.is_dir():
        raise FileNotFoundError(f"{p} is not a folder or manifest.json")
    spec, bids, unknown = [], [], []
    for child in sorted(p.iterdir()):
        if child.is_dir():
            if SKIP_DIR_RE.search(child.name):
                continue
            files = sorted(str(f.relative_to(p)) for f in child.rglob("*") if f.suffix.lower() in SUPPORTED_EXT)
            if not files:
                continue
            if SPEC_NAME_RE.search(child.name):
                spec += files
            elif re.search(r"bids?|quotes?|proposals?|offers?", child.name, re.I):
                bids += [BidSpec(files=[f]) for f in files]
            else:
                bids.append(BidSpec(files=files, label=child.name))
        elif child.suffix.lower() in SUPPORTED_EXT:
            rel = str(child.relative_to(p))
            if SPEC_NAME_RE.search(child.stem):
                spec.append(rel)
            else:
                unknown.append(rel)
    bids += [BidSpec(files=[f]) for f in unknown]
    return LevelerRequest(spec_or_rfp_docs=spec, bids=bids, project=p.name), p


def _abs(base: Path, f: str) -> str:
    fp = Path(f)
    return str(fp if fp.is_absolute() else (base / fp))


# --------------------------------------------------------------- prompts
SYSTEM = (
    "You are a meticulous construction estimator leveling bids for a procurement team. You read every word, "
    "including cover letters, footnotes, notes, exclusions lists, clarifications, terms and conditions and cell "
    "comments. You never guess: if a bid is silent on something, you say not_mentioned. " + RECEIPT_RULES
)


def _scope_prompt(batch: str, package: str) -> str:
    return (
        f"PACKAGE: {package or 'unspecified'}\n\nFrom the specification / RFP text below, list the distinct scope items a "
        "bidder must furnish or perform (equipment, services, deliverables). Use short noun phrases close to the "
        "document's own words. Mark critical=true only if the document says the item is critical/essential/must not be "
        "excluded, or it is the package's primary equipment. Also list bid requirements the document states: minimum "
        "bid validity, minimum warranty, required on-site / need-by date, lead-time requirements. Every item needs a "
        f"receipt.\n\nDOCUMENT TEXT:\n{batch}"
    )


def _scope_from_bid_prompt(batch: str, package: str) -> str:
    return (
        f"PACKAGE: {package or 'unspecified'}\n\nThere is no specification. From this bid text, list the distinct scope "
        "items it prices, includes, excludes or mentions (equipment, services, deliverables). Short noun phrases. "
        "critical=true only for the package's primary equipment and anything needed to energize/commission it. "
        f"Every item needs a receipt.\n\nBID TEXT:\n{batch}"
    )


def _bid_prompt(batch: str, scope: list[dict], package: str, hints: str, part: str) -> str:
    scope_txt = "\n".join(f"- {s['id']}: {s['name']}" + (" (critical)" if s.get("critical") else "") for s in scope)
    return (
        f"PACKAGE: {package or 'unspecified'}\nYou are reading {part} of ONE bidder's documents.\n\nSCOPE LIST:\n{scope_txt}\n\n"
        "For EVERY scope id give a coverage entry with status:\n"
        "  included = the bid clearly includes it IN THE BASE TOTAL (its own priced line, or stated as included in the base / lump sum)\n"
        "  An item offered only as an option / alternate / 'add $X' that is NOT in the base total is NOT included: "
        "status=excluded, priced_as=option, price=the add amount.\n"
        "  excluded = the bid says it is excluded / not included / not in contract\n"
        "  by_others = the bid says others or the owner provide it\n"
        "  allowance = the bid carries an allowance amount for it\n"
        "  not_mentioned = this text says nothing about it (silence is NOT exclusion)\n"
        "  ambiguous = the text is unclear or contradicts itself about it\n"
        "If the item has its own price, give price and priced_as: line (inside the base total), option (an add / "
        "alternate NOT in the total), allowance. If it is bundled with other items under one price, priced_as=lump and "
        "price=null. An exclusion in a footnote or note overrides a line that seems to include it: report excluded and "
        "quote the footnote.\n\n"
        "Also extract: vendor_name exactly as the bidder writes its own company name; bid_date; stated_total = the "
        "bid's own base total exactly as written (not your sum); every priced line exactly as listed (kind: base, "
        "option, alternate, allowance, tax, subtotal, total, unit_rate; map to scope_ids); conditions of every type "
        "(validity, payment, escalation, freight, lead_time, warranty, liquidated_damages, taxes, bonds, assumption, "
        "clarification, exclusion) with numeric value+unit where stated; lead time in weeks (low/high).\n"
        "confidence = your own 0-1 rating.\n\n"
        f"PATTERN HINTS (sentences a regex flagged as possible exclusions/conditions; verify each yourself):\n{hints}\n\n"
        f"BID TEXT:\n{batch}"
    )


# --------------------------------------------------------------- extraction
def extract(req: LevelerRequest, base: Path, run: Run, llm: LLMClient, holds: Holds,
            preloaded: dict[str, Document] | None = None) -> dict:
    spec_paths = [_abs(base, f) for f in req.spec_or_rfp_docs]
    bid_paths = [[_abs(base, f) for f in b.files] for b in req.bids]
    all_paths = spec_paths + [p for b in bid_paths for p in b]
    roles = {p: "spec" for p in spec_paths} | {p: "bid" for b in bid_paths for p in b}
    docs, inputs, skipped = prepare_docs(all_paths, run, llm, holds, roles, preloaded)
    by_path = {d.path: d for d in docs.values()}
    for p, d in (preloaded or {}).items():
        by_path[p] = docs[d.id]
    spec_docs = [by_path[p] for p in spec_paths if p in by_path]
    bids = []
    for i, paths in enumerate(bid_paths, start=1):
        bdocs = [by_path[p] for p in paths if p in by_path]
        bids.append({"bid_id": f"B{i}", "label": req.bids[i - 1].label, "doc_ids": [d.id for d in bdocs]})

    # 1. scope list
    run.step("scope")
    scope: list[dict] = []
    requirements: list[dict] = []
    raw_items: list[tuple[ScopeItemRaw, str]] = []
    if spec_docs:
        for d in spec_docs:
            for bi, batch in enumerate(doc_text_batches(d)):
                out, err = llm.json_call(task=f"scope:{d.id}:b{bi}", system=SYSTEM, schema=ScopeOut,
                                         user=_scope_prompt(batch, req.package or ""), max_tokens=8192)
                if out is None:
                    skipped.append(f"Scope extraction failed for {d.filename} part {bi + 1}: {err}")
                    continue
                raw_items += [(it, d.id) for it in out.items]
                for r in out.bid_requirements:
                    rec = check_receipts([r.receipt], docs, d.id)
                    requirements.append({"type": r.type.lower().strip(), "value": r.value, "unit": r.unit.lower(),
                                         "date": r.date, "summary": r.summary, "receipts": [x.model_dump() for x in rec]})
    else:
        for b in bids:
            for did in b["doc_ids"]:
                for bi, batch in enumerate(doc_text_batches(docs[did])):
                    out, err = llm.json_call(task=f"scope_from_bid:{did}:b{bi}", system=SYSTEM, schema=ScopeOut,
                                             user=_scope_from_bid_prompt(batch, req.package or ""), max_tokens=8192)
                    if out:
                        raw_items += [(it, did) for it in out.items]
    scope = _merge_scope(raw_items, docs, req.critical_items)
    if not scope:
        holds.open("scope:empty", "missing_evidence",
                   "No scope list could be built from the documents, so nothing can be leveled. Is there a spec or RFP?",
                   options=["Re-run with a spec/RFP file"], blocking=["leveling"])

    # 2. per-bid extraction
    for bi_n, b in enumerate(bids, start=1):
        run.step(f"reading bid {bi_n}/{len(bids)}", done=bi_n - 1, total=len(bids))
        merged = BidExtraction()
        parts = []
        for did in b["doc_ids"]:
            d = docs[did]
            hints = hints_text(scan(d))
            batches = doc_text_batches(d)
            for k, batch in enumerate(batches):
                part = f"part {k + 1} of {len(batches)} of document {did}"
                out, err = llm.json_call(task=f"bid:{did}:b{k}", system=SYSTEM, schema=BidExtraction,
                                         user=_bid_prompt(batch, scope, req.package or "", hints, part), max_tokens=16000)
                if out is None:
                    skipped.append(f"Could not read {d.filename} part {k + 1}: {err}")
                    holds.open(f"read:{did}:{k}", "missing_evidence",
                               f"No usable reading of {d.filename} (part {k + 1}). Error: {err}. "
                               f"Bid {b['bid_id']} is incomplete until someone reads it.",
                               options=["Re-run later", "I'll read it myself"], blocking=[b["bid_id"]])
                    continue
                parts.append((did, out))
        b.update(_merge_bid(parts, docs, scope))
        b["read_ok"] = bool(parts)

    # 3. skeptic: try to refute every 'included' / 'allowance' claim and each total
    run.step("skeptic")
    for b in bids:
        name = b.get("vendor") or b["bid_id"]
        for did in b["doc_ids"]:
            claims = []
            for sid, cov in b["coverage"].items():
                if cov["status"] in ("included", "allowance") and did in {r["doc_id"] for r in cov["receipts"]}:
                    sname = next((s["name"] for s in scope if s["id"] == sid), sid)
                    claims.append((f"{b['bid_id']}:{sid}", f"{name} includes '{sname}' in its bid" +
                                   (f" (priced {cov['price']:,.0f})" if cov.get("price") else "")))
            if b.get("total_receipt") and b["total_receipt"]["doc_id"] == did:
                claims.append((f"{b['bid_id']}:total", f"{poss(name)} base bid total is {b['stated_total']:,.0f} and it covers the full scope"))
            if not claims:
                continue
            res = skeptic_review(llm, docs[did], claims, docs,
                                 context_note="Pay special attention to footnotes, notes, exclusion lists and terms.")
            for fid, (state, rec, reason) in res.items():
                b.setdefault("skeptic", {})[fid] = {"state": state, "receipt": rec.model_dump() if rec else None,
                                                    "reason": reason}

    # 4. deterministic safety net: exclusion sentences nobody accounted for
    for b in bids:
        b["unaccounted"] = _unaccounted_exclusions(b, docs, scope)

    state = {"request": req.model_dump(), "base": str(base), "scope": scope, "requirements": requirements,
             "bids": bids, "inputs": [i.model_dump() for i in inputs], "skipped": skipped,
             "spec_doc_ids": [d.id for d in spec_docs], "holds_extract": [h.model_dump() for h in holds.all()]}
    run.save_state("leveler_state", state)
    return state


def _merge_scope(raw: list[tuple[ScopeItemRaw, str]], docs: dict[str, Document], extra_critical: list[str]) -> list[dict]:
    from rapidfuzz import fuzz

    items: list[dict] = []
    for it, did in raw:
        name = it.name.strip()
        if not name:
            continue
        dup = next((x for x in items if fuzz.token_set_ratio(key(x["name"]), key(name)) >= 88), None)
        rec = check_receipts([it.receipt], docs, did)
        if dup:
            dup["critical"] = dup["critical"] or it.critical
            if not dup["receipts"] and rec:
                dup["receipts"] = [r.model_dump() for r in rec]
            continue
        items.append({"name": name, "description": it.description, "critical": bool(it.critical),
                      "receipts": [r.model_dump() for r in rec]})
    for it in items:
        if any(fuzz.token_set_ratio(key(c), key(it["name"])) >= 85 for c in extra_critical):
            it["critical"] = True
    for i, it in enumerate(items, start=1):
        it["id"] = f"S{i:02d}"
    return items


def _merge_bid(parts: list[tuple[str, BidExtraction]], docs: dict[str, Document], scope: list[dict]) -> dict:
    """Merge readings of every part of one bid. Exclusions anywhere beat inclusions; real contradictions are kept."""
    out: dict[str, Any] = {"vendor": None, "vendor_receipt": None, "bid_date": "", "stated_total": None,
                           "total_receipt": None, "total_agree": None, "line_items": [], "coverage": {}, "conditions": [],
                           "lead_time": None, "contradictions": []}
    rank = {"excluded": 5, "by_others": 5, "allowance": 3, "included": 2, "ambiguous": 1, "not_mentioned": 0}
    scope_ids = {s["id"] for s in scope}
    for did, ex in parts:
        if ex.vendor_name and not out["vendor"]:
            rec = check_receipts([ex.vendor_receipt], docs, did)
            out["vendor"], out["vendor_receipt"] = ex.vendor_name.strip(), (rec[0].model_dump() if rec else None)
        out["bid_date"] = out["bid_date"] or ex.bid_date
        if ex.stated_total is not None and ex.total_receipt:
            rec = check_receipts([ex.total_receipt], docs, did)
            if rec and (out["total_receipt"] is None or (rec[0].verified and not out["total_receipt"]["verified"])):
                out["stated_total"], out["total_receipt"] = ex.stated_total, rec[0].model_dump()
                out["total_agree"] = amount_in_text(ex.stated_total, rec[0].quote) if rec[0].verified else False
        for li in ex.line_items:
            rec = check_receipts([li.receipt], docs, did)
            entry = {"description": li.description, "amount": li.amount, "kind": (li.kind or "base").lower().strip(),
                     "scope_ids": [s for s in li.scope_ids if s in scope_ids], "receipts": [r.model_dump() for r in rec],
                     "agree": (amount_in_text(li.amount, rec[0].quote) if rec and rec[0].verified and li.amount is not None else None)}
            if not any(e["description"] == entry["description"] and e["amount"] == entry["amount"] for e in out["line_items"]):
                out["line_items"].append(entry)
        for c in ex.coverage:
            if c.scope_id not in scope_ids:
                continue
            st = c.status.lower().strip().replace(" ", "_").replace("-", "_")
            st = {"by_other": "by_others", "not_included": "excluded", "notmentioned": "not_mentioned"}.get(st, st)
            if st not in STATUSES:
                st = "ambiguous"
            rec = check_receipts([c.receipt], docs, did) if c.receipt else []
            entry = {"status": st, "price": c.price, "priced_as": (c.priced_as or "").lower().strip(), "note": c.note,
                     "receipts": [r.model_dump() for r in rec], "self": max(0.0, min(1.0, c.confidence or 0.7)),
                     "agree": (amount_in_text(c.price, rec[0].quote) if rec and rec[0].verified and c.price else None)}
            prev = out["coverage"].get(c.scope_id)
            if prev is None or prev["status"] == "not_mentioned":
                out["coverage"][c.scope_id] = entry
            elif entry["status"] == "not_mentioned":
                continue
            elif {prev["status"], entry["status"]} & {"excluded", "by_others"} and {prev["status"], entry["status"]} & {"included"}:
                win, lose = (entry, prev) if rank[entry["status"]] > rank[prev["status"]] else (prev, entry)
                win = dict(win)
                win["contradicts"] = lose
                out["coverage"][c.scope_id] = win
            elif rank[entry["status"]] > rank[prev["status"]]:
                out["coverage"][c.scope_id] = entry
        for cond in ex.conditions:
            rec = check_receipts([cond.receipt], docs, did)
            entry = {"type": cond.type.lower().strip().replace(" ", "_"), "summary": cond.summary, "value": cond.value,
                     "unit": cond.unit.lower().strip(), "receipts": [r.model_dump() for r in rec],
                     "self": max(0.0, min(1.0, cond.confidence or 0.7))}
            if not any(e["type"] == entry["type"] and e["summary"] == entry["summary"] for e in out["conditions"]):
                out["conditions"].append(entry)
        if ex.lead_time_weeks_low or ex.lead_time_weeks_high:
            rec = check_receipts([ex.lead_time_receipt], docs, did) if ex.lead_time_receipt else []
            lo = ex.lead_time_weeks_low or ex.lead_time_weeks_high
            hi = ex.lead_time_weeks_high or lo
            out["lead_time"] = {"low": lo, "high": hi, "receipts": [r.model_dump() for r in rec]}
    for s in scope:
        out["coverage"].setdefault(s["id"], {"status": "not_mentioned", "price": None, "priced_as": "", "note": "",
                                             "receipts": [], "self": 0.6, "agree": None})
    return out


def _unaccounted_exclusions(b: dict, docs: dict[str, Document], scope: list[dict]) -> list[dict]:
    """Exclusion-looking sentences that no finding cites. Mapped to scope where we can."""
    cited: list[tuple[str, str]] = []
    for cov in b["coverage"].values():
        for r in cov["receipts"] + (cov.get("contradicts") or {}).get("receipts", []):
            cited.append((r["doc_id"], key(r["quote"])))
    for c in b["conditions"]:
        for r in c["receipts"]:
            cited.append((r["doc_id"], key(r["quote"])))
    out = []
    for did in b["doc_ids"]:
        for f in scan(docs[did]):
            if f.kind != "exclusion":
                continue
            fk = key(f.text)
            if any(d == did and (q and (q in fk or fk in q or _overlap(q, fk))) for d, q in cited):
                continue
            best = max(scope, key=lambda s: mentions(s["name"], f.text), default=None)
            sc = mentions(best["name"], f.text) if best else 0
            out.append({"doc_id": did, "page": f.page, "text": f.text,
                        "scope_id": best["id"] if best and sc >= 67 else None, "score": sc})
    return out


def _overlap(a: str, b: str) -> bool:
    from rapidfuzz import fuzz

    return len(a) > 15 and len(b) > 15 and fuzz.partial_ratio(a, b) >= 90


# ------------------------------------------------------------------ compute
def compute(state: dict, run: Run, resolutions: dict[str, dict]) -> Envelope:
    """Pure Python. Same facts + same resolutions = same answer."""
    docs = load_docs(run)
    req = LevelerRequest.model_validate(state["request"])
    holds = Holds(SPECIALIST, resolutions)
    for h in state.get("holds_extract", []):  # holds raised while reading (scans, failed reads)
        holds.restore(h)
    guard = EntityGuard(docs)
    scope = state["scope"]
    sname = {s["id"]: s["name"] for s in scope}
    critical = {s["id"] for s in scope if s.get("critical")}
    bids = state["bids"]
    findings: list[Finding] = []
    R = lambda lst: [Receipt.model_validate(r) for r in (lst or [])]  # noqa: E731
    as_of = _date(req.as_of_date) or date.today()
    need_by = _date(req.need_by_date) or _req_date(state.get("requirements", []))

    # scope list findings
    for s in scope:
        f = Finding(id=f"F-scope-{s['id']}", specialist=SPECIALIST, kind="scope_item", subject=s["id"],
                    claim=f"{s['id']} {s['name']}" + (" (critical)" if s.get("critical") else ""), status="listed",
                    values={"name": s["name"], "critical": s.get("critical", False)}, receipts=R(s["receipts"]))
        findings.append(finalize_finding(f, 0.9, docs, holds))

    rows: dict[str, dict] = {}
    bids = [b for b in bids if b.get("read_ok", True)]  # unread bids are already held; don't pile on
    for b in bids:
        bid, vend = b["bid_id"], b.get("vendor")
        vrec = R([b["vendor_receipt"]]) if b.get("vendor_receipt") else []
        vendor_ok = bool(vend) and any(guard.vendor_in_doc(vend, docs[d]) for d in b["doc_ids"] if d in docs)
        label = vend if vendor_ok else f"{bid} ({docs[b['doc_ids'][0]].filename if b['doc_ids'] else 'no file'})"
        b["label_display"] = label
        f = Finding(id=f"F-{bid}-vendor", specialist=SPECIALIST, kind="vendor", subject=bid,
                    claim=f"{bid} is from {label}." if vendor_ok else f"{bid}: the bidder's name could not be confirmed in its own documents.",
                    status="identified" if vendor_ok else "unconfirmed", values={"vendor": vend if vendor_ok else None}, receipts=vrec)
        if not vendor_ok:
            h = holds.open(f"vendor:{bid}", "entity_unknown",
                           f"Who is {bid}? The name read from the bid ({vend or 'none'}) does not appear in {', '.join(b['doc_ids'])}.",
                           options=["Accept as read", "Reject this finding"], blocking=[f.id], receipts=vrec)
            f.hold_point_id = h.id
        findings.append(finalize_finding(f, 0.95, docs, holds))
        rows[bid] = {"bid_id": bid, "vendor": label, "vendor_confirmed": vendor_ok, "docs": b["doc_ids"]}

    # matrix, totals, arithmetic, conditions
    matrix: dict[str, dict[str, dict]] = {}
    for b in bids:
        bid, name = b["bid_id"], rows[b["bid_id"]]["vendor"]
        matrix[bid] = {}
        sk = b.get("skeptic", {})
        # --- coverage
        for s in scope:
            sid = s["id"]
            cov = dict(b["coverage"].get(sid) or {"status": "not_mentioned", "receipts": [], "self": 0.6})
            fid = f"F-{bid}-{sid}"
            status = cov["status"]
            receipts = R(cov["receipts"])
            override = holds.resolution(f"scope:{bid}:{sid}")
            f = Finding(id=fid, specialist=SPECIALIST, kind="scope_status", subject=f"{bid}:{sid}",
                        claim="", status=status, values={"scope_id": sid, "price": cov.get("price"),
                                                         "priced_as": cov.get("priced_as"), "note": cov.get("note", "")},
                        receipts=receipts)
            skv = sk.get(f"{bid}:{sid}")
            if skv:
                f.skeptic = skv["state"]
            # contradictions inside the bid
            if cov.get("contradicts"):
                other = cov["contradicts"]
                f.receipts = receipts + R(other["receipts"])
                h = holds.open(f"scope:{bid}:{sid}", "ambiguous_scope",
                               f"{name} contradicts itself on {sname[sid]}: one place says {other['status'].replace('_', ' ')}, "
                               f"another says {status.replace('_', ' ')}. Which governs?",
                               options=["Treat as included", "Treat as excluded", "Ask vendor (keep held)"],
                               blocking=[fid], receipts=f.receipts)
                f.hold_point_id, f.status = h.id, "ambiguous"
            # skeptic found a verified contradiction
            if skv and skv["state"] == "objects" and skv.get("receipt"):
                orec = Receipt.model_validate(skv["receipt"])
                f.receipts = f.receipts + [orec]
                h = holds.open(f"scope:{bid}:{sid}", "skeptic_objects",
                               f"Skeptic objects: {name} reads as including {sname[sid]}, but p.{orec.page_or_row} says "
                               f"“{orec.quote}”. Which governs?",
                               options=["Treat as included", "Treat as excluded", "Ask vendor (keep held)"],
                               blocking=[fid], receipts=f.receipts)
                f.hold_point_id, f.status = h.id, "ambiguous"
            # absence check: model says not mentioned, does the text mention it?
            if status == "not_mentioned":
                hits = _mention_evidence(sname[sid], b["doc_ids"], docs)
                if hits:
                    rec = verify(Receipt(doc_id=hits[0][0], page_or_row=str(hits[0][1]), quote=hits[0][2]), docs)
                    f.receipts = [rec] if rec.verified else []
                    f.status = "ambiguous"
                    h = holds.open(f"scope:{bid}:{sid}", "ambiguous_scope",
                                   f"{name} looked silent on {sname[sid]}, but this line mentions it: “{hits[0][2][:160]}”. "
                                   f"Included, excluded, or unclear?",
                                   options=["Treat as included", "Treat as excluded", "Ask vendor (keep held)"],
                                   blocking=[fid], receipts=f.receipts)
                    f.hold_point_id = h.id
                elif sid in critical:
                    h = holds.open(f"scope:{bid}:{sid}", "missing_evidence",
                                   f"{name} says nothing about {sname[sid]}, which is critical. Silence isn't exclusion, "
                                   f"but it shouldn't be assumed to be in the price either.",
                                   options=["Treat as included", "Treat as excluded", "Ask vendor (keep held)"],
                                   blocking=[fid, "recommendation"])
                    f.hold_point_id = h.id
            # deterministic exclusion sentences that point at this item
            for ux in b.get("unaccounted", []):
                if ux["scope_id"] == sid and f.status == "included":
                    rec = verify(Receipt(doc_id=ux["doc_id"], page_or_row=str(ux["page"]), quote=ux["text"][:300]), docs)
                    f.receipts = f.receipts + ([rec] if rec.verified else [])
                    h = holds.open(f"scope:{bid}:{sid}", "ambiguous_scope",
                                   f"{name} reads as including {sname[sid]}, but this sentence looks like an exclusion: "
                                   f"“{ux['text'][:180]}”. Which governs?",
                                   options=["Treat as included", "Treat as excluded", "Ask vendor (keep held)"],
                                   blocking=[fid], receipts=f.receipts)
                    f.hold_point_id, f.status = h.id, "ambiguous"
            # human answer wins
            eff = f.status
            if override:
                o = override.lower()
                eff = "included" if "included" in o else "excluded" if "excluded" in o else eff
                f.values["human_override"] = override
            f.values["effective_status"] = eff
            f.claim = _scope_claim(name, sname[sid], f.status, cov, f.values.get("human_override"))
            agree = cov.get("agree")
            absent = f.status == "not_mentioned" and not f.receipts
            finalize_finding(f, 0.9 if absent else cov.get("self", 0.7), docs, holds, agreement=agree,
                             hold_key=f"scope:{bid}:{sid}", absence_checked=absent,
                             options=["Treat as included", "Treat as excluded", "Ask vendor (keep held)"])
            findings.append(f)
            matrix[bid][sid] = {"status": f.status, "effective": eff, "price": cov.get("price"),
                                "priced_as": cov.get("priced_as"), "finding_id": fid, "hold": f.hold_point_id,
                                "receipts": [r.model_dump() for r in f.receipts]}

        # --- stated total + arithmetic (Python adds; the model only reads)
        stated = b.get("stated_total")
        trec = R([b["total_receipt"]]) if b.get("total_receipt") else []
        lines = [li for li in b["line_items"] if li.get("amount") is not None]
        sum_info = _arith(stated, lines)
        ft = Finding(id=f"F-{bid}-total", specialist=SPECIALIST, kind="total", subject=bid,
                     claim=f"{poss(name)} stated total is {_m(stated)}." if stated is not None else f"{name}: no stated total found.",
                     status="stated" if stated is not None else "missing", values={"stated_total": stated}, receipts=trec)
        if sk.get(f"{bid}:total"):
            ft.skeptic = sk[f"{bid}:total"]["state"]
        if stated is None:
            h = holds.open(f"total:{bid}", "missing_evidence", f"No total found on {poss(name)} bid. What is it?",
                           options=["Use sum of lines", "Ask vendor (keep held)"], blocking=[ft.id, "recommendation"])
            ft.hold_point_id = h.id
        findings.append(finalize_finding(ft, 0.9, docs, holds, agreement=b.get("total_agree")))
        fa = Finding(id=f"F-{bid}-arith", specialist=SPECIALIST, kind="arithmetic", subject=bid, claim="", status="",
                     values=sum_info, receipts=trec + [r for li in lines for r in R(li["receipts"])][:12])
        total_choice = holds.resolution(f"arith:{bid}")
        if sum_info["status"] == "mismatch":
            fa.status = "mismatch"
            fa.claim = (f"{poss(name)} lines add to {_m(sum_info['lines_sum'])}; its stated total is {_m(stated)}. "
                        f"Off by {_m(abs(sum_info['difference']))}.")
            h = holds.open(f"arith:{bid}", "ambiguous_scope",
                           f"{poss(name)} lines add to {_m(sum_info['lines_sum'])} but the bid says {_m(stated)}. Which number governs?",
                           options=["Stated total governs", "Sum of lines governs", "Ask vendor (keep held)"],
                           blocking=[fa.id, "recommendation"], receipts=fa.receipts[:6])
            fa.hold_point_id = h.id
        elif sum_info["status"] == "ok":
            fa.status = "ok"
            fa.claim = f"{poss(name)} lines add up to its stated total ({_m(stated)})."
        else:
            fa.status = "not_checked"
            fa.claim = f"{name}: not enough priced lines to re-add ({sum_info.get('reason', '')})."
        fa.confidence, fa.confidence_parts = (0.99, {"computed": 1.0}) if fa.status in ("ok", "mismatch") else (0.6, {"computed": 0.0})
        findings.append(fa)

        # --- conditions (validity, warranty, escalation ...)
        for ci, c in enumerate(b["conditions"]):
            fc = Finding(id=f"F-{bid}-cond{ci + 1}", specialist=SPECIALIST, kind="condition", subject=bid,
                         claim=f"{name}: {c['summary']}", status=c["type"],
                         values={"type": c["type"], "value": c["value"], "unit": c["unit"]}, receipts=R(c["receipts"]))
            flag = _check_condition(c, state.get("requirements", []), b.get("bid_date"), as_of)
            if flag:
                fc.values["flag"] = flag
                fc.claim = fc.claim.rstrip()
                fc.claim += ("" if fc.claim.endswith((".", "?", "!")) else ".") + f" {flag}"
            agree = None
            if c.get("value") is not None and fc.receipts and fc.receipts[0].verified:
                agree = str(int(c["value"])) in key(fc.receipts[0].quote) if float(c["value"]).is_integer() else None
            findings.append(finalize_finding(fc, c.get("self", 0.8), docs, holds, agreement=agree))
        for ui, ux in enumerate(b.get("unaccounted", [])):
            if ux["scope_id"]:
                continue
            rec = verify(Receipt(doc_id=ux["doc_id"], page_or_row=str(ux["page"]), quote=ux["text"][:300]), docs)
            fx = Finding(id=f"F-{bid}-ux{ui + 1}", specialist=SPECIALIST, kind="condition", subject=bid,
                         claim=f"{name}, fine print: “{ux['text'][:200]}” (found by pattern scan; not on our scope list).",
                         status="exclusion", values={"type": "exclusion", "found_by": "pattern"}, receipts=[rec])
            findings.append(finalize_finding(fx, 0.7, docs, holds))
        # --- lead time
        lt = b.get("lead_time")
        if lt:
            fl = Finding(id=f"F-{bid}-lead", specialist=SPECIALIST, kind="lead_time", subject=bid,
                         claim=f"{name}: lead time {_wk(lt)}.", status="stated",
                         values={"weeks_low": lt["low"], "weeks_high": lt["high"]}, receipts=R(lt["receipts"]))
            if need_by:
                latest = as_of + timedelta(weeks=lt["high"])
                fl.values["arrives_by_worst"] = latest.isoformat()
                if latest > need_by:
                    fl.claim += f" From {as_of.isoformat()} that lands {latest.isoformat()}, after the {need_by.isoformat()} need-by date."
                    fl.values["late"] = True
            findings.append(finalize_finding(fl, 0.85, docs, holds))
        rows[bid].update(stated_total=stated, lines_sum=sum_info.get("lines_sum"), arith=sum_info["status"],
                         total_choice=total_choice, lead_time=lt and {"low": lt["low"], "high": lt["high"]},
                         bid_date=b.get("bid_date"))

    # leveling
    attach_resolutions(findings, holds)
    eff = {bid: {sid: m["effective"] if not (m.get("hold") and holds.items[m["hold"]].status == "open" and m["status"] == "ambiguous") else "ambiguous"
                 for sid, m in matrix[bid].items()} for bid in matrix}
    leveled = _level(rows, matrix, eff, scope, critical)
    for bid, lv in leveled.items():
        rows[bid].update(lv)
        name = rows[bid]["vendor"]
        adders_txt = "; ".join(f"{sname[a['scope_id']]} +{_m(a['low'])}" + (f"-{_m(a['high'])}" if a["high"] != a["low"] else "") +
                               f" ({a['basis']})" for a in lv["adders"]) or "no gaps to price"
        unp = ", ".join(sname[s] for s in lv["unpriced_gaps"])
        fl = Finding(id=f"F-{bid}-leveled", specialist=SPECIALIST, kind="leveled_price", subject=bid,
                     claim=f"{name} levels to {_range(lv['leveled_low'], lv['leveled_high'])}. Adders: {adders_txt}." +
                           (f" Unpriced gaps: {unp}." if unp else ""),
                     status="leveled" if not lv["unpriced_gaps"] else "leveled_with_unpriced_gaps",
                     values=lv, receipts=[Receipt.model_validate(r) for a in lv["adders"] for r in a["receipts"]][:8])
        fl.confidence, fl.confidence_parts = (0.95 if not lv["unpriced_gaps"] else 0.7), {"computed": 1.0}
        findings.append(fl)

    # ranking + recommendation
    rec = _recommend(rows, matrix, scope, critical, holds, findings, as_of, need_by, req)
    guard_findings(findings, guard, holds)
    attach_resolutions(findings, holds)

    inputs = state["inputs"]
    env = Envelope(run_id=run.run_id, specialist=SPECIALIST, created_at=now_iso(), inputs=inputs, findings=findings,
                   hold_points=holds.all(), skipped=state.get("skipped", []),
                   result={"project": req.project, "package": req.package, "currency": req.currency,
                           "as_of_date": as_of.isoformat(), "need_by_date": need_by.isoformat() if need_by else None,
                           "scope": [{k: s[k] for k in ("id", "name", "critical", "description")} for s in scope],
                           "bids": [rows[b["bid_id"]] for b in bids], "matrix": matrix, "recommendation": rec,
                           "requirements": state.get("requirements", [])})
    env.status = "partial" if state.get("skipped") else "complete"
    return env


# ------------------------------------------------------------------ helpers
def _m(v) -> str:
    return "n/a" if v is None else f"${v:,.0f}"


def _range(lo, hi) -> str:
    return _m(lo) if lo == hi else f"{_m(lo)}-{_m(hi)}"


def _wk(lt: dict) -> str:
    return f"{lt['low']:g} weeks" if lt["low"] == lt["high"] else f"{lt['low']:g}-{lt['high']:g} weeks"


def _date(s: str | None) -> date | None:
    if not s:
        return None
    try:
        return dparser.parse(str(s)).date()
    except (ValueError, OverflowError):
        return None


def _req_date(reqs: list[dict]) -> date | None:
    for r in reqs:
        if r["type"] in ("need_by", "required_on_site", "delivery") and (r.get("date") or r.get("summary")):
            d = _date(r.get("date")) or _first_date(r.get("summary", ""))
            if d:
                return d
    return None


def _first_date(s: str) -> date | None:
    m = re.search(r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}", s)
    return _date(m.group(0)) if m else None


def _scope_claim(name: str, item: str, status: str, cov: dict, override: str | None) -> str:
    p = cov.get("price")
    pa = cov.get("priced_as") or ""
    if status == "included":
        s = f"{name} includes {item}" + (f" at {_m(p)}" if p and pa != "option" else " in its lump sum" if pa == "lump" else "") + "."
    elif status in ("excluded", "by_others"):
        s = f"{name} {'excludes' if status == 'excluded' else 'leaves to others'} {item}" + (f"; offered as an option at {_m(p)}" if p and pa == "option" else "") + "."
    elif status == "allowance":
        s = f"{name} carries an allowance for {item}" + (f" of {_m(p)}" if p else "") + "."
    elif status == "not_mentioned":
        s = f"{name} is silent on {item}."
    else:
        s = f"{name} is unclear on {item}."
    if override:
        s += f" Human ruling: {override}."
    return s


def _arith(stated: float | None, lines: list[dict]) -> dict:
    by_kind: dict[str, float] = {}
    for li in lines:
        by_kind[li["kind"]] = by_kind.get(li["kind"], 0.0) + float(li["amount"])
    base = by_kind.get("base", 0.0) + by_kind.get("line", 0.0)
    if stated is None or base == 0:
        return {"status": "not_checked", "lines_sum": base or None, "reason": "no stated total" if stated is None else "no base lines"}
    combos = {"base": base, "base+tax": base + by_kind.get("tax", 0), "base+allowance": base + by_kind.get("allowance", 0),
              "base+tax+allowance": base + by_kind.get("tax", 0) + by_kind.get("allowance", 0)}
    for name, v in combos.items():
        if abs(v - stated) <= 1.0:
            return {"status": "ok", "lines_sum": round(v, 2), "difference": 0.0, "basis": name}
    # a subtotal line may already equal the stated total (lines double-listed)
    if any(abs(float(li["amount"]) - stated) <= 1.0 for li in lines if li["kind"] in ("subtotal",)):
        return {"status": "ok", "lines_sum": stated, "difference": 0.0, "basis": "subtotal"}
    return {"status": "mismatch", "lines_sum": round(base, 2), "difference": round(base - stated, 2), "basis": "base"}


def _mention_evidence(item: str, doc_ids: list[str], docs: dict[str, Document]) -> list[tuple[str, int, str]]:
    from ..textnorm import sentences

    hits = []
    for did in doc_ids:
        d = docs.get(did)
        if not d:
            continue
        for pg in d.pages:
            for s in sentences(pg.text):
                if len(s) < 400 and mentions(item, s) >= 99:
                    hits.append((did, pg.n, s))
    return hits[:3]


def _check_condition(c: dict, reqs: list[dict], bid_date: str | None, as_of: date) -> str | None:
    t, v, u = c["type"], c.get("value"), (c.get("unit") or "")
    if v is None:
        return None
    for r in reqs:
        if r["type"] != t or r.get("value") is None:
            continue
        rv, ru = r["value"], (r.get("unit") or u)
        if ru[:3] == u[:3] and v < rv:
            return f"Spec asks for at least {rv:g} {ru}; this is {v:g} {u}."
    if t == "validity" and u.startswith("day"):
        start = _date(bid_date) or None
        if start:
            exp = start + timedelta(days=int(v))
            if exp < as_of + timedelta(days=14):
                return f"Expires {exp.isoformat()}" + (" (already lapsed)." if exp < as_of else ", inside two weeks.")
    return None


def _level(rows: dict, matrix: dict, eff: dict, scope: list[dict], critical: set[str]) -> dict:
    out = {}
    for bid, row in rows.items():
        stated, lsum, choice = row.get("stated_total"), row.get("lines_sum"), (row.get("total_choice") or "").lower()
        if row.get("arith") == "mismatch":
            if choice.startswith("stated"):
                base_lo = base_hi = stated
            elif choice.startswith("sum"):
                base_lo = base_hi = lsum
            else:
                base_lo, base_hi = min(stated, lsum), max(stated, lsum)
        else:
            base_lo = base_hi = stated if stated is not None else lsum
        adders, unpriced = [], []
        lo, hi = base_lo or 0.0, base_hi or 0.0
        for s in scope:
            sid = s["id"]
            st = eff[bid][sid]
            if st not in GAP_STATUSES:
                continue
            m = matrix[bid][sid]
            if m.get("priced_as") == "option" and m.get("price"):
                adders.append({"scope_id": sid, "low": m["price"], "high": m["price"], "basis": "own option",
                               "receipts": m["receipts"][:1]})
                lo += m["price"]
                hi += m["price"]
                continue
            others = [(ob, matrix[ob][sid]) for ob in matrix if ob != bid and eff[ob][sid] == "included"
                      and matrix[ob][sid].get("price") and matrix[ob][sid].get("priced_as") in ("line", "option", "")]
            if others:
                prices = [o[1]["price"] for o in others]
                a_lo = 0.0 if st in ("not_mentioned", "ambiguous") else min(prices)
                a_hi = max(prices)
                basis = ("others priced it " + ", ".join(f"{ob} {_m(o['price'])}" for ob, o in others))
                if st in ("not_mentioned", "ambiguous"):
                    basis = "silent; may be in lump sum, " + basis
                adders.append({"scope_id": sid, "low": a_lo, "high": a_hi, "basis": basis,
                               "receipts": [r for _, o in others for r in o["receipts"][:1]]})
                lo += a_lo
                hi += a_hi
            elif st in ("excluded", "by_others") or sid in critical:
                unpriced.append(sid)
        out[bid] = {"base_low": base_lo, "base_high": base_hi, "leveled_low": round(lo, 2), "leveled_high": round(hi, 2),
                    "leveled_mid": round((lo + hi) / 2, 2), "adders": adders, "unpriced_gaps": unpriced}
    return out


def _recommend(rows, matrix, scope, critical, holds: Holds, findings: list[Finding], as_of: date, need_by: date | None,
               req: LevelerRequest) -> dict:
    tie = trust("leveling_tie_pct")
    priced = [r for r in rows.values() if r.get("leveled_mid")]
    ranked = sorted(priced, key=lambda r: (r["leveled_mid"], len(r["unpriced_gaps"])))
    for i, r in enumerate(ranked, start=1):
        r["rank"] = i
    if not ranked:
        h = holds.open("award", "missing_evidence", "No bid could be priced, so there is nothing to recommend.",
                       options=["Re-run with readable bids"], blocking=["recommendation"])
        return {"status": "held", "hold_point_id": h.id, "reasons": ["no priced bids"], "ranking": []}
    top = ranked[0]
    blockers = []
    open_ids = {h.id for h in holds.all() if h.status == "open"}
    for f in findings:
        if f.subject and (f.subject == top["bid_id"] or f.subject.startswith(top["bid_id"] + ":")) and f.hold_point_id in open_ids:
            sid = f.values.get("scope_id")
            if f.kind == "arithmetic" or (f.kind == "total" and f.status == "missing") or (sid in critical) or f.kind == "vendor":
                blockers.append((f.hold_point_id, f.claim))
    for sid in top["unpriced_gaps"]:
        if sid in critical:
            blockers.append((None, f"{top['vendor']} has an unpriced critical gap: {next(s['name'] for s in scope if s['id'] == sid)}."))
    reasons, before = [], []
    runner = ranked[1] if len(ranked) > 1 else None
    gap_pct = ((runner["leveled_mid"] - top["leveled_mid"]) / top["leveled_mid"] * 100) if runner else None
    human = holds.resolution("award")
    ranking = [{"rank": r["rank"], "bid_id": r["bid_id"], "vendor": r["vendor"], "leveled_low": r["leveled_low"],
                "leveled_high": r["leveled_high"], "leveled_mid": r["leveled_mid"], "unpriced_gaps": r["unpriced_gaps"]} for r in ranked]
    late = None
    if need_by and top.get("lead_time"):
        arrive = as_of + timedelta(weeks=top["lead_time"]["high"])
        if arrive > need_by:
            late = f"{poss(top['vendor'])} quoted lead time ({top['lead_time']['high']:g} weeks) lands {arrive.isoformat()}, after the {need_by.isoformat()} need-by date."
    # open (non-blocking) holds on the top bid go in the Before-you-sign box
    for h in holds.all():
        if h.status == "open" and any(b.startswith(f"F-{top['bid_id']}-") for b in h.blocking) and h.id not in {b[0] for b in blockers}:
            before.append(h.question_for_human)
    for f in findings:
        if f.subject == top["bid_id"] and f.kind == "condition" and f.values.get("flag"):
            before.append(f.claim)
    if human:
        chosen = next((r for r in ranked if r["vendor"] in human or r["bid_id"] in human), None)
        if chosen:
            return {"status": "chosen_by_human", "bid_id": chosen["bid_id"], "vendor": chosen["vendor"],
                    "reasons": [f"Chosen by a human at hold point {Holds.make_id('award')}: {human}."],
                    "before_you_sign": before, "ranking": ranking, "lead_time": chosen.get("lead_time")}
    if blockers or (gap_pct is not None and gap_pct < tie) or late:
        why = [b[1] for b in blockers]
        if gap_pct is not None and gap_pct < tie:
            why.append(f"{top['vendor']} and {runner['vendor']} are within {gap_pct:.1f}% after leveling (threshold {tie:g}%).")
        if late:
            why.append(late)
        opts = [f"Award to {r['vendor']}" for r in ranked[:3]] + ["Hold the award"]
        h = holds.open("award", "ambiguous_scope",
                       "No award recommendation yet. " + " ".join(why[:4]), options=opts,
                       blocking=["recommendation"] + [b[0] for b in blockers if b[0]])
        return {"status": "held", "hold_point_id": h.id, "bid_id": top["bid_id"], "vendor": top["vendor"],
                "reasons": why, "before_you_sign": before, "ranking": ranking, "lead_time": top.get("lead_time"),
                "provisional": True}
    reasons.append(f"Lowest leveled price: {_range(top['leveled_low'], top['leveled_high'])}.")
    if runner:
        reasons.append(f"Next is {runner['vendor']} at {_range(runner['leveled_low'], runner['leveled_high'])}, "
                       f"{gap_pct:.1f}% higher on the midpoint.")
    if top.get("lead_time"):
        reasons.append(f"Lead time {_wk(top['lead_time'])}" + (f", inside the {need_by.isoformat()} need-by date." if need_by else "."))
    if top["adders"]:
        reasons.append("Leveling added " + ", ".join(f"{next(s['name'] for s in scope if s['id'] == a['scope_id'])} ({a['basis']})" for a in top["adders"]) + ".")
    fr = Finding(id="F-recommendation", specialist=SPECIALIST, kind="recommendation", subject=top["bid_id"],
                 claim=f"Recommend award to {top['vendor']}. " + " ".join(reasons), status="recommended",
                 values={"bid_id": top["bid_id"]})
    fr.confidence, fr.confidence_parts = 0.9 if not before else 0.8, {"computed": 1.0}
    findings.append(fr)
    return {"status": "recommended", "bid_id": top["bid_id"], "vendor": top["vendor"], "reasons": reasons,
            "before_you_sign": before, "ranking": ranking, "lead_time": top.get("lead_time")}


# --------------------------------------------------------------------- entry
def level_bids(path: str | Path | None = None, req: LevelerRequest | None = None, base: Path | None = None,
               run_id: str | None = None, provider: str | None = None, preloaded: dict[str, Document] | None = None,
               write_outputs: bool = True) -> Envelope:
    if req is None:
        req, base = request_from_path(path)
    base = Path(base or ".").resolve()
    run = Run(SPECIALIST, run_id, request={"request": req.model_dump(), "base": str(base)})
    llm = LLMClient(run, provider)
    holds = Holds(SPECIALIST)
    if not llm.available:
        run.audit("no_provider", problems=llm.problems)
    state = run.load_state("leveler_state") if run.resumed else None
    if state is None:
        state = extract(req, base, run, llm, holds, preloaded)
    env = compute(state, run, run.load_state("resolutions") or {})
    env.metrics = run.metrics
    if not llm.available:
        env.status = "failed"
        env.skipped.insert(0, "No LLM provider configured: " + "; ".join(llm.problems))
    if write_outputs:
        from ..outputs import write_leveler_outputs

        env.outputs = write_leveler_outputs(env, run)
    return run.finish(env)


def recompute(run_id: str) -> Envelope:
    run = Run(SPECIALIST, run_id)
    state = run.load_state("leveler_state")
    prev = run.load_state("envelope")
    env = compute(state, run, run.load_state("resolutions") or {})
    if prev:
        env.metrics = Envelope.model_validate(prev).metrics
        env.created_at = prev.get("created_at", env.created_at)
    from ..outputs import write_leveler_outputs

    env.outputs = write_leveler_outputs(env, run)
    m = env.metrics
    run.metrics = m
    write_envelope(run.dir, env)
    run.audit("recomputed", open_holds=len(env.open_holds()))
    return env
