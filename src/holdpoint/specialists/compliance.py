"""Spec & Submittal Compliance. Every requirement gets complies / deviates / missing / unclear
with two receipts (spec clause, submittal page). Numbers are compared by pint, never by the model."""
from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, Field, field_validator
from rank_bm25 import BM25Okapi

from ..entities import EntityGuard
from ..llm import LLMClient
from ..models import ComplianceRequest, Document, Envelope, Finding, Receipt
from ..pipeline import (RECEIPT_RULES, RawReceipt, attach_resolutions, check_receipts, doc_text_batches,
                        finalize_finding, guard_findings, load_docs, prepare_docs, skeptic_review)
from ..run import Holds, Run, now_iso
from ..scan import mentions
from ..textnorm import compact, key, numbers, sentences
from ..units import compare

SPECIALIST = "compliance"
OPTS = ["Accept as complies", "Treat as deviation", "Ask vendor (keep held)"]


def _num(v):
    if v is None or isinstance(v, (int, float)):
        return v
    m = re.search(r"-?\d+(?:\.\d+)?", str(v).replace(",", ""))
    return float(m.group(0)) if m else None


class RequirementRaw(BaseModel):
    clause: str = Field("", description="clause id exactly as written, e.g. 2.1.C")
    text: str = Field(description="the requirement in a short sentence")
    modality: str = Field("shall", description="shall | shall_not | should")
    kind: str = Field("feature", description="numeric | standard | feature | material | test | other")
    parameter: str = ""
    op: str = Field("", description=">= | <= | = | range (numeric only)")
    value: float | None = None
    value_max: float | None = None
    unit: str = ""
    standards: list[str] = Field(default_factory=list, description="standard designations exactly as written")
    receipt: RawReceipt = RawReceipt()

    _v = field_validator("value", "value_max", mode="before")(lambda cls, v: _num(v))


class ReqOut(BaseModel):
    requirements: list[RequirementRaw] = []


class JudgeRaw(BaseModel):
    req_id: str
    status: str = Field(description="complies | deviates | missing | unclear")
    offered_value: float | None = None
    offered_unit: str = ""
    offered_text: str = ""
    receipt: RawReceipt | None = None
    note: str = ""
    confidence: float = 0.7

    _v = field_validator("offered_value", mode="before")(lambda cls, v: _num(v))


class JudgeOut(BaseModel):
    results: list[JudgeRaw] = []


SYSTEM = ("You are a senior electrical engineer reviewing a supplier submittal against the project specification, "
          "line by line. You never assume compliance: if the submittal does not say it, it is missing. " + RECEIPT_RULES)


def _req_prompt(batch: str) -> str:
    return (
        "List every atomic technical requirement in this specification text that a product submittal or datasheet can "
        "demonstrate: ratings, capacities, materials, construction, listed standards, accessories, factory tests. Skip "
        "commercial terms (price, validity, payment) and site-execution steps. One requirement per item; split clauses "
        "that state several things. For numeric limits give op/value/unit exactly as written (e.g. op '>=', value 65, "
        "unit 'kA'). List referenced standards exactly as written. Every item needs a receipt quoting the clause.\n\n"
        f"SPECIFICATION TEXT:\n{batch}")


def _judge_prompt(reqs: list[dict], passages: str) -> str:
    rtxt = "\n".join(
        f"- {r['id']} [{r['clause']}] {r['text']}" + (f" (limit: {r['op']} {r['value']} {r['unit']})" if r.get("value") is not None else "")
        + (f" (standards: {', '.join(r['standards'])})" if r.get("standards") else "") for r in reqs)
    return (
        "For each requirement, decide what the SUBMITTAL says:\n"
        "  complies = the submittal states something that meets it\n  deviates = the submittal states something different\n"
        "  missing = the submittal does not address it\n  unclear = it addresses it but you can't tell\n"
        "For numeric requirements give the offered value and unit exactly as the submittal states them (we compare "
        "numbers ourselves). Quote the submittal text you relied on as the receipt (doc_id and page as tagged). For "
        f"missing, give no receipt.\n\nREQUIREMENTS:\n{rtxt}\n\nSUBMITTAL TEXT:\n{passages}")


# ------------------------------------------------------------------ extract
def extract(req: ComplianceRequest, run: Run, llm: LLMClient, holds: Holds, preloaded=None, upstream_docs=None) -> dict:
    roles = {p: "spec" for p in req.spec_docs} | {p: "submittal" for p in req.submittal_docs}
    docs, inputs, skipped = prepare_docs(req.spec_docs + req.submittal_docs, run, llm, holds, roles, preloaded)
    by_path = {d.path: d for d in docs.values()}
    spec = [by_path[p] for p in req.spec_docs if p in by_path]
    subs = [by_path[p] for p in req.submittal_docs if p in by_path]

    run.step("requirements")
    reqs: list[dict] = []
    for d in spec:
        for bi, batch in enumerate(doc_text_batches(d)):
            out, err = llm.json_call(task=f"reqs:{d.id}:b{bi}", system=SYSTEM, schema=ReqOut, user=_req_prompt(batch), max_tokens=12000)
            if out is None:
                skipped.append(f"Requirement extraction failed on {d.filename} part {bi + 1}: {err}")
                holds.open(f"reqread:{d.id}:{bi}", "missing_evidence", f"We couldn't read the requirements in {d.filename} (part {bi + 1}): {err}.",
                           options=["Re-run later"], blocking=["compliance"])
                continue
            for r in out.requirements:
                rec = check_receipts([r.receipt], docs, d.id)
                reqs.append({**r.model_dump(exclude={"receipt"}), "spec_doc": d.id, "receipts": [x.model_dump() for x in rec]})
    for i, r in enumerate(reqs, start=1):
        r["id"] = f"R{i:02d}"

    # BM25 over submittal chunks
    chunks: list[tuple[str, int, str]] = []
    for d in subs:
        for pg in d.pages:
            if pg.source_mode == "needs_transcription":
                continue
            buf = ""
            for s in pg.text.split("\n"):
                buf += s + "\n"
                if len(buf) > 500:
                    chunks.append((d.id, pg.n, buf))
                    buf = ""
            if buf.strip():
                chunks.append((d.id, pg.n, buf))
    bm = BM25Okapi([key(c[2]).split() or ["_"] for c in chunks]) if chunks else None
    for r in reqs:
        if bm:
            q = key(" ".join([r["text"], r.get("parameter", "")] + r.get("standards", []))).split()
            scores = bm.get_scores(q)
            top = sorted(range(len(chunks)), key=lambda i: -scores[i])[:3]
            r["candidates"] = [{"doc_id": chunks[i][0], "page": chunks[i][1], "score": round(float(scores[i]), 2)} for i in top]

    run.step("judging")
    judged: dict[str, dict] = {}
    sub_text_len = sum(len(p.text) for d in subs for p in d.pages)
    for bi in range(0, len(reqs), 10):
        group = reqs[bi: bi + 10]
        if sub_text_len <= 16000:
            passages = "\n\n".join(b for d in subs for b in doc_text_batches(d))
        else:
            pages = {(c["doc_id"], c["page"]) for r in group for c in r.get("candidates", [])}
            passages = "\n\n".join(f"[doc={d} page={n}]\n{docs[d].page(n).text}" for d, n in sorted(pages))
        out, err = llm.json_call(task=f"judge:{bi}", system=SYSTEM, schema=JudgeOut, user=_judge_prompt(group, passages), max_tokens=12000)
        if out is None:
            skipped.append(f"Judging failed for {group[0]['id']}-{group[-1]['id']}: {err}")
            continue
        for j in out.results:
            rec = check_receipts([j.receipt], docs, subs[0].id if subs else None) if j.receipt and j.receipt.quote else []
            judged[j.req_id] = {**j.model_dump(exclude={"receipt"}), "receipts": [x.model_dump() for x in rec]}

    # skeptic: try to refute each 'complies'
    run.step("skeptic")
    sk: dict[str, dict] = {}
    for d in subs:
        claims = [(r["id"], f"The submittal meets: {r['text']}") for r in reqs
                  if judged.get(r["id"], {}).get("status", "").lower() == "complies"]
        if claims:
            for rid, (state, rec, reason) in skeptic_review(llm, d, claims, docs).items():
                if state != "not_run" or rid not in sk:
                    sk[rid] = {"state": state, "receipt": rec.model_dump() if rec else None, "reason": reason}
    state = {"request": req.model_dump(), "reqs": reqs, "judged": judged, "skeptic": sk, "inputs": [i.model_dump() for i in inputs],
             "skipped": skipped, "spec_ids": [d.id for d in spec], "sub_ids": [d.id for d in subs],
             "holds_extract": [h.model_dump() for h in holds.all()]}
    run.save_state("compliance_state", state)
    return state


# ------------------------------------------------------------------ compute
def compute(state: dict, run: Run, resolutions: dict) -> Envelope:
    docs = load_docs(run)
    req = ComplianceRequest.model_validate(state["request"])
    holds = Holds(SPECIALIST, resolutions)
    for h in state.get("holds_extract", []):
        holds.restore(h)
    guard = EntityGuard(docs)
    subs = [docs[i] for i in state["sub_ids"] if i in docs]
    sub_compact = compact("\n".join(d.text for d in subs))
    findings: list[Finding] = []
    counts = {"requirements": 0, "complies": 0, "deviates": 0, "missing": 0, "unclear": 0}

    if req.vendor and subs and not any(guard.vendor_in_doc(req.vendor, d) for d in subs):
        f = Finding(id="F-vendor-match", specialist=SPECIALIST, kind="disagreement", subject="vendor",
                    claim=f"The leveler picked {req.vendor}, but that name doesn't appear in the submittal ({', '.join(d.filename for d in subs)}). "
                          f"Wrong submittal, or a different supplier?", status="mismatch")
        h = holds.open("vendor-match", "ambiguous_scope", f.claim, options=["It's the right submittal", "Wrong submittal: stop"], blocking=["compliance"])
        f.hold_point_id, f.confidence = h.id, 0.3
        findings.append(f)

    for r in state["reqs"]:
        rid = r["id"]
        j = state["judged"].get(rid)
        spec_rec = [Receipt.model_validate(x) for x in r["receipts"]]
        sub_rec = [Receipt.model_validate(x) for x in (j or {}).get("receipts", [])]
        status = (j or {}).get("status", "unclear").lower().strip()
        status = status if status in ("complies", "deviates", "missing", "unclear") else "unclear"
        selfc = float((j or {}).get("confidence") or 0.6)
        vals = {"clause": r.get("clause"), "spec_doc": r["spec_doc"], "kind": r.get("kind"), "required": None,
                "offered": None, "compare": None}
        agree = None
        if j is None:
            status, selfc = "unclear", 0.3
        # numbers: pint decides
        if r.get("value") is not None and j and j.get("offered_value") is not None:
            st, why = compare(r.get("op") or "=", r["value"], r.get("unit", ""), j["offered_value"], j.get("offered_unit", ""), r.get("value_max"))
            vals.update(required=f"{r.get('op', '')} {r['value']:g} {r.get('unit', '')}".strip(),
                        offered=f"{j['offered_value']:g} {j.get('offered_unit', '')}".strip(), compare=why)
            if st != "unclear":
                if status != st:
                    vals["model_said"] = status
                status = st
            agree = bool(sub_rec and sub_rec[0].verified and _fmtnum(j["offered_value"]) in numbers(sub_rec[0].quote))
        # standards: must literally appear in the submittal
        missing_std = [s for s in r.get("standards", []) if compact(s) and compact(s) not in sub_compact]
        if missing_std and status == "complies":
            status = "missing"
            vals["missing_standards"] = missing_std
        # absence check for 'missing'
        absent_ok = False
        if status == "missing" and not missing_std:
            hits = [(d.id, pg.n, s) for d in subs for pg in d.pages for s in sentences(pg.text)
                    if len(s) < 300 and mentions(r.get("parameter") or r["text"], s) >= 99]
            if hits:
                from ..verify import verify

                rec = verify(Receipt(doc_id=hits[0][0], page_or_row=str(hits[0][1]), quote=hits[0][2]), docs)
                sub_rec = [rec] if rec.verified else []
                status = "unclear"
                vals["note"] = "the model said missing, but the submittal mentions it"
            else:
                absent_ok = True
        override = holds.resolution(f"req:{rid}")
        claim = _claim(r, status, vals, j)
        f = Finding(id=f"F-{rid}", specialist=SPECIALIST, kind="requirement", subject=rid, claim=claim, status=status,
                    values=vals, receipts=spec_rec + sub_rec)
        skv = state["skeptic"].get(rid)
        if skv and status == "complies":
            f.skeptic = skv["state"]
            if skv["state"] == "objects" and skv.get("receipt"):
                orec = Receipt.model_validate(skv["receipt"])
                f.receipts.append(orec)
                h = holds.open(f"req:{rid}", "skeptic_objects",
                               f"{r.get('clause') or rid}: we read the submittal as compliant, but the skeptic found “{orec.quote}”. Complies?",
                               options=OPTS, blocking=[f.id], receipts=f.receipts)
                f.hold_point_id = h.id
        if status == "unclear" and not f.hold_point_id:
            h = holds.open(f"req:{rid}", "ambiguous_scope", f"{r.get('clause') or rid}: {claim} Complies or not?",
                           options=OPTS, blocking=[f.id], receipts=f.receipts)
            f.hold_point_id = h.id
        if override:
            f.values["human_override"] = override
            f.status = "complies" if "complies" in override.lower() else "deviates" if "deviation" in override.lower() else f.status
        # missing items rest on a spec receipt plus a whole-document search, so score them that way
        # a 'missing' item rests on the spec quote plus a whole-submittal search that found nothing
        finalize_finding(f, 1.0 if vals.get("compare") else selfc, docs, holds, agreement=agree,
                         hold_key=f"req:{rid}", options=OPTS,
                         absence_checked=absent_ok and bool(spec_rec) and all(x.verified for x in spec_rec))
        counts["requirements"] += 1
        counts[f.status if f.status in counts else "unclear"] = counts.get(f.status if f.status in counts else "unclear", 0) + 1
        findings.append(f)
    guard_findings(findings, guard, holds)
    attach_resolutions(findings, holds)
    env = Envelope(run_id=run.run_id, specialist=SPECIALIST, created_at=now_iso(), inputs=state["inputs"], findings=findings,
                   hold_points=holds.all(), skipped=state.get("skipped", []),
                   result={"vendor": req.vendor, "summary": counts,
                           "resubmittal_needed": counts["deviates"] + counts["missing"] > 0})
    env.status = "partial" if state.get("skipped") else "complete"
    return env


def _fmtnum(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else str(v)


def _claim(r: dict, status: str, vals: dict, j: dict | None) -> str:
    c = r.get("clause") or r["id"]
    base = r["text"].rstrip(".")
    if status == "complies":
        return f"{c} complies: {base}." + (f" ({vals['compare']})" if vals.get("compare") else "")
    if status == "deviates":
        return f"{c} deviates: {base}." + (f" {vals['compare']}." if vals.get("compare") else (f" Submittal says: {j.get('offered_text')}" if j and j.get("offered_text") else ""))
    if status == "missing":
        if vals.get("missing_standards"):
            return f"{c}: submittal never mentions {', '.join(vals['missing_standards'])}."
        return f"{c}: submittal doesn't address it: {base}."
    return f"{c} unclear: {base}." + (f" {vals['note']}." if vals.get("note") else "")


# -------------------------------------------------------------------- entry
def check_compliance(spec_docs: list[str], submittal_docs: list[str], vendor: str | None = None, run_id: str | None = None,
                     provider: str | None = None, preloaded: dict[str, Document] | None = None, upstream_run_id: str | None = None) -> Envelope:
    req = ComplianceRequest(spec_docs=[str(Path(p).resolve()) for p in spec_docs],
                            submittal_docs=[str(Path(p).resolve()) for p in submittal_docs], vendor=vendor,
                            upstream_run_id=upstream_run_id)
    run = Run(SPECIALIST, run_id, request=req.model_dump())
    llm = LLMClient(run, provider)
    holds = Holds(SPECIALIST)
    state = run.load_state("compliance_state") if run.resumed else None
    if state is None:
        state = extract(req, run, llm, holds, preloaded)
    env = compute(state, run, run.load_state("resolutions") or {})
    if upstream_run_id:
        env.upstream = [upstream_run_id]
    env.metrics = run.metrics
    if not llm.available:
        env.status = "failed"
        env.skipped.insert(0, "No LLM provider configured: " + "; ".join(llm.problems))
    return run.finish(env)


def recompute(run_id: str) -> Envelope:
    run = Run(SPECIALIST, run_id)
    prev = Envelope.model_validate(run.load_state("envelope"))
    env = compute(run.load_state("compliance_state"), run, run.load_state("resolutions") or {})
    env.metrics, env.created_at, env.upstream = prev.metrics, prev.created_at, prev.upstream
    (run.dir / "envelope.json").write_text(env.model_dump_json(indent=1), encoding="utf-8")
    run.audit("recomputed", open_holds=len(env.open_holds()))
    return env
